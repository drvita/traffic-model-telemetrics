from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Optional

import requests

from src.capture.dahua_events import DahuaEvent, DahuaEventSubscriber
from src.capture.preroll_buffer import PreRollBuffer
from src.capture.rtsp_reader import RTSPReader
from src.config.settings import EdgeSettings, load_settings
from src.diagnostics import DiagnosticState, get_diagnostic_state, safe_diag_call
from src.storage.sqlite_db import run_edge_migrations
from src.transport.burst_sender import BurstSender
from src.transport.live_relay import LiveStreamRelay
from src.transport.offline_queue import OfflineQueueManager
from src.vision.motion_filter import MotionFilter
from src.vision.yolo_worker import HumanDetectionResult, YOLOWorker

logger = logging.getLogger("edge_client.main")


class EdgeClientOrchestrator:
    """Orquestador headless de ingesta RTSP/Webcam, MOG2, YOLO11n, ráfagas 15s y cola offline."""

    def __init__(
        self,
        settings: Optional[EdgeSettings] = None,
        readers: Optional[dict[int, RTSPReader]] = None,
        motion_filters: Optional[dict[int, MotionFilter]] = None,
        yolo_worker: Optional[YOLOWorker] = None,
        burst_sender: Optional[BurstSender] = None,
        queue_manager: Optional[OfflineQueueManager] = None,
        live_relay: Optional[LiveStreamRelay] = None,
        dahua_subscriber: Optional[DahuaEventSubscriber] = None,
        diag_state: Optional[DiagnosticState] = None,
    ) -> None:
        self.settings = settings or load_settings()
        self.diag_state = diag_state or get_diagnostic_state()
        channels = [self.settings.rtsp_cams[0]] if self.settings.webcam_mode else self.settings.rtsp_cams

        self.queue_manager = queue_manager or OfflineQueueManager(
            settings=self.settings,
            diag_state=self.diag_state,
        )
        self.burst_sender = burst_sender or BurstSender(
            settings=self.settings,
            queue_manager=self.queue_manager,
        )
        self.live_relay = live_relay or LiveStreamRelay(settings=self.settings)

        self.readers: dict[int, RTSPReader] = readers or {
            ch: RTSPReader(
                channel=ch,
                settings=self.settings,
                http_session=requests.Session(),
            )
            for ch in channels
        }
        self.motion_filters: dict[int, MotionFilter] = motion_filters or {
            ch: MotionFilter(
                channel=ch,
                area_minima=self.settings.area_minima,
                debounce_seconds=self.settings.debounce_seconds,
                burst_size=self.settings.yolo_burst_frames,
            )
            for ch in self.readers
        }
        self.yolo_worker = yolo_worker or YOLOWorker(
            settings=self.settings,
            diag_state=self.diag_state,
        )
        if self.yolo_worker.on_human_confirmed is None:
            self.yolo_worker.on_human_confirmed = self._on_human_confirmed
        self.diag_state.init_channels(list(self.readers.keys()))

        self.dahua_subscriber = dahua_subscriber or DahuaEventSubscriber(
            settings=self.settings,
            on_event=self._on_dahua_event,
        )

        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._started = False
        self._burst_executor: Optional[ThreadPoolExecutor] = None
        self._pending_futures: list[Future] = []
        self._futures_lock = threading.Lock()
        self._camera_state_lock = threading.Lock()
        self._active_camera_events: dict[int, str] = {}
        self._camera_cooldown_until: dict[int, float] = {}
        self._time_fn = time.monotonic
        pre_roll_seconds = max(0, int(getattr(self.settings, "burst_pre_roll_seconds", 3)))
        self.preroll_buffers: dict[int, PreRollBuffer] = {
            ch: PreRollBuffer(
                seconds=pre_roll_seconds,
                fps=self.settings.burst_fps,
                time_fn=lambda: float(self._time_fn()),
            )
            for ch in self.readers
        }
        self._frame_counters: dict[int, int] = {ch: 0 for ch in self.readers}

    def get_active_event_uuid(self, channel: int) -> Optional[str]:
        """Retorna el identificador de evento activo en curso para un canal, o None."""
        with self._camera_state_lock:
            return self._active_camera_events.get(int(channel))

    def is_channel_busy(self, channel: int) -> bool:
        """Indica si el canal ya tiene una serie de ráfaga humana en transmisión."""
        with self._camera_state_lock:
            return int(channel) in self._active_camera_events

    def is_channel_in_cooldown(self, channel: int) -> bool:
        """Indica si el canal está en ventana de enfriamiento anti-saturación tras una serie."""
        with self._camera_state_lock:
            until_ts = self._camera_cooldown_until.get(int(channel), 0.0)
            return float(self._time_fn()) < until_ts

    def is_camera_within_schedule(self, channel: int) -> bool:
        """Gancho preparado para reglas horarias por cámara (por defecto activo 24/7)."""
        _ = channel
        return True

    def _release_camera_event(
        self,
        channel: int,
        client_event_uuid: str,
        capped_by_max_frames: bool = False,
    ) -> None:
        ch = int(channel)
        cooldown = (
            float(getattr(self.settings, "camera_max_cap_cooldown_seconds", 20.0))
            if capped_by_max_frames
            else float(getattr(self.settings, "camera_cooldown_seconds", 6.0))
        )
        with self._camera_state_lock:
            if self._active_camera_events.get(ch) == client_event_uuid:
                self._active_camera_events.pop(ch, None)
            if cooldown > 0:
                self._camera_cooldown_until[ch] = float(self._time_fn()) + cooldown
            motion_filter = self.motion_filters.get(ch)
            if motion_filter is not None and hasattr(motion_filter, "reset"):
                motion_filter.reset()
            preroll_buf = self.preroll_buffers.get(ch)
            if preroll_buf is not None:
                preroll_buf.clear()

    def _execute_burst(self, detection: HumanDetectionResult) -> None:
        reader = self.readers.get(detection.channel)
        summary: dict[str, object] = {}

        def _hd_provider():
            if reader is not None:
                return reader.capture_hd_frame()
            return detection.frame

        try:
            summary = self.burst_sender.send_burst(
                detection=detection,
                hd_frame_provider=_hd_provider,
                person_presence_fn=self.yolo_worker.evaluate_single_frame,
                pre_roll_frames=getattr(detection, "pre_roll_frames", None),
            )
            logger.info(
                "Evento %s canal #%d finalizado: frames_sent=%s queued=%s early_exit=%s extended=%s capped=%s",
                summary.get("client_event_uuid"),
                detection.channel,
                summary.get("frames_sent"),
                summary.get("frames_queued"),
                summary.get("early_exit"),
                summary.get("extended_series"),
                summary.get("capped_by_max_frames"),
            )
        finally:
            self._release_camera_event(
                channel=detection.channel,
                client_event_uuid=detection.client_event_uuid,
                capped_by_max_frames=bool(summary.get("capped_by_max_frames", False)),
            )

    def _on_human_confirmed(self, detection: HumanDetectionResult) -> None:
        """Bloquea un único identificador activo por cámara y despacha la serie sin duplicados."""
        if self._stop_event.is_set():
            return
        ch = int(detection.channel)
        if not self.is_camera_within_schedule(ch):
            logger.debug("Canal #%d fuera de horario de monitoreo; descartando evento.", ch)
            return

        with self._camera_state_lock:
            now_mono = float(self._time_fn())
            existing_uuid = self._active_camera_events.get(ch)
            cooldown_until = self._camera_cooldown_until.get(ch, 0.0)
            if existing_uuid is not None or now_mono < cooldown_until:
                logger.debug(
                    "Canal #%d ya tiene serie activa (%s) o cooldown vigente; omitiendo %s",
                    ch,
                    existing_uuid,
                    detection.client_event_uuid,
                )
                return
            self._active_camera_events[ch] = detection.client_event_uuid

        if self._started and self._burst_executor is not None:
            try:
                fut = self._burst_executor.submit(self._execute_burst, detection)
            except Exception:
                self._release_camera_event(ch, detection.client_event_uuid, capped_by_max_frames=False)
                raise
            with self._futures_lock:
                self._pending_futures = [f for f in self._pending_futures if not f.done()]
                self._pending_futures.append(fut)
            fut.add_done_callback(self._discard_done_future)
            return
        self._execute_burst(detection)

    def _discard_done_future(self, fut: Future) -> None:
        with self._futures_lock:
            self._pending_futures = [f for f in self._pending_futures if f is not fut and not f.done()]

    def wait_pending_bursts(self, timeout: float = 5.0) -> None:
        with self._futures_lock:
            pending = list(self._pending_futures)
        for fut in pending:
            fut.result(timeout=timeout)

    def _on_dahua_event(self, event: DahuaEvent) -> None:
        ch = int(event.camera_channel)
        reader = self.readers.get(ch)
        if reader is None:
            return
        if (
            self.is_channel_busy(ch)
            or self.is_channel_in_cooldown(ch)
            or not self.is_camera_within_schedule(ch)
        ):
            return
        frames = []
        for _ in range(max(1, min(3, self.settings.yolo_burst_frames))):
            ok, frame = reader.read_frame(max_reconnect_attempts=1)
            if ok and frame is not None:
                frames.append(frame)
        if frames:
            preroll_buf = self.preroll_buffers.get(ch)
            pre_roll_snapshot = preroll_buf.snapshot_recent() if preroll_buf is not None else []
            self.yolo_worker.submit_burst(
                channel=ch,
                frames=frames,
                pre_roll_frames=pre_roll_snapshot,
            )

    def step_channel(self, channel: int) -> bool:
        """Ejecuta un ciclo de lectura -> MOG2 -> pre-roll -> encolado YOLO respetando serie activa y cooldown."""
        reader = self.readers.get(channel)
        motion_filter = self.motion_filters.get(channel)
        if reader is None or motion_filter is None:
            return False

        ok, frame = reader.read_frame(max_reconnect_attempts=1)
        if not ok or frame is None:
            safe_diag_call(self.diag_state, "record_camera_offline", channel)
            return False

        safe_diag_call(self.diag_state, "record_camera_frame", channel)
        self._frame_counters[channel] = self._frame_counters.get(channel, 0) + 1
        if self.settings.skip_frames > 1 and (self._frame_counters[channel] % self.settings.skip_frames) != 0:
            return True

        if self.live_relay.is_active(channel=channel):
            self.live_relay.push_frame(channel, frame)

        if (
            self.is_channel_busy(channel)
            or self.is_channel_in_cooldown(channel)
            or not self.is_camera_within_schedule(channel)
        ):
            return True

        preroll_buf = self.preroll_buffers.get(channel)
        motion_res = motion_filter.apply(frame)
        if motion_res.burst_ready and motion_res.burst_frames:
            safe_diag_call(
                self.diag_state,
                "record_motion",
                channel=channel,
                area_px=getattr(motion_res, "max_area", 0),
            )
            pre_roll_snapshot = preroll_buf.snapshot_recent() if preroll_buf is not None else []
            self.yolo_worker.submit_burst(
                channel=channel,
                frames=motion_res.burst_frames,
                pre_roll_frames=pre_roll_snapshot,
            )
        elif preroll_buf is not None:
            preroll_buf.push(frame)
        return True

    def _camera_loop(self, channel: int) -> None:
        reader = self.readers[channel]
        reader.open()
        while not self._stop_event.is_set():
            try:
                ok = self.step_channel(channel)
                time.sleep(0.03 if ok else 0.5)
            except Exception as exc:
                logger.warning("Error en hilo de cámara #%d: %s", channel, exc)
                time.sleep(1.0)
        reader.close()

    def _maintenance_loop(self) -> None:
        last_heartbeat = 0.0
        while not self._stop_event.is_set():
            try:
                self.queue_manager.sync_pending()
                self.live_relay.poll_commands()
                now = time.monotonic()
                if (now - last_heartbeat) >= self.settings.heartbeat_interval_seconds:
                    online = [ch for ch, r in self.readers.items() if r.is_online]
                    offline = [ch for ch, r in self.readers.items() if not r.is_online]
                    self.burst_sender.send_heartbeat(cameras_online=online, cameras_offline=offline)
                    last_heartbeat = now
            except Exception as exc:
                logger.debug("Error en ciclo de mantenimiento edge: %s", exc)
            self._stop_event.wait(timeout=10.0)

    def _dahua_events_loop(self) -> None:
        while not self._stop_event.is_set():
            self.dahua_subscriber.listen_once(timeout=30.0)
            if not self._stop_event.is_set():
                self._stop_event.wait(timeout=5.0)

    def start(self) -> None:
        run_edge_migrations(self.queue_manager.db_path)
        self._stop_event.clear()
        self._started = True
        self._burst_executor = ThreadPoolExecutor(
            max_workers=min(12, max(2, len(self.readers))),
            thread_name_prefix="edge-burst",
        )
        self.yolo_worker.start()

        for ch in self.readers:
            t = threading.Thread(target=self._camera_loop, args=(ch,), daemon=True, name=f"edge-cam-{ch}")
            t.start()
            self._threads.append(t)

        maint = threading.Thread(target=self._maintenance_loop, daemon=True, name="edge-maintenance")
        maint.start()
        self._threads.append(maint)

        if not self.settings.webcam_mode and self.settings.enable_dahua_events:
            ev_thread = threading.Thread(target=self._dahua_events_loop, daemon=True, name="edge-dahua-events")
            ev_thread.start()
            self._threads.append(ev_thread)

        logger.info(
            "EdgeClientOrchestrator iniciado (modo=%s, canales=%s)",
            "webcam" if self.settings.webcam_mode else "rtsp-dahua",
            list(self.readers.keys()),
        )

    def stop(self) -> None:
        self._stop_event.set()
        self._started = False
        self.dahua_subscriber.stop()
        self.yolo_worker.stop()
        if self._burst_executor is not None:
            self._burst_executor.shutdown(wait=True, cancel_futures=False)
            self._burst_executor = None
        for t in self._threads:
            if t.is_alive():
                t.join(timeout=1.5)
        for reader in self.readers.values():
            reader.close()


def main() -> None:
    orchestrator = EdgeClientOrchestrator()
    orchestrator.start()
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        logger.info("Deteniendo EdgeClientOrchestrator de forma segura...")
        orchestrator.stop()


if __name__ == "__main__":
    main()

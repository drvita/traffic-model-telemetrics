from __future__ import annotations

import logging
import os
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np
import requests

from src.config.settings import (
    MAX_BURST_FRAMES_LIMIT,
    EdgeSettings,
    build_device_auth_headers,
    load_settings,
)
from src.diagnostics import safe_diag_call
from src.storage.sqlite_db import (
    mark_event_failed,
    mark_event_synced,
    mark_frame_failed,
    mark_frame_sent_and_cleanup,
)
from src.transport.offline_queue import OfflineQueueManager
from src.vision.yolo_worker import HumanDetectionResult

logger = logging.getLogger("edge_client.transport.burst_sender")


def collect_device_telemetry() -> dict[str, float]:
    """Lee métricas livianas del nodo Edge (temperatura RPi5, CPU %, RAM %)."""
    cpu_temp_c = 0.0
    thermal_file = Path("/sys/class/thermal/thermal_zone0/temp")
    if thermal_file.is_file():
        try:
            cpu_temp_c = round(float(thermal_file.read_text(encoding="utf-8").strip()) / 1000.0, 1)
        except (OSError, ValueError):
            cpu_temp_c = 0.0

    cpu_percent = 0.0
    ram_percent = 0.0
    try:
        import psutil

        cpu_percent = float(psutil.cpu_percent(interval=None))
        ram_percent = float(psutil.virtual_memory().percent)
    except Exception:
        try:
            load1, _, _ = os.getloadavg()
            cores = os.cpu_count() or 1
            cpu_percent = round(min(100.0, (load1 / cores) * 100.0), 1)
        except OSError:
            cpu_percent = 0.0

    return {
        "cpu_temp_c": cpu_temp_c,
        "cpu_percent": cpu_percent,
        "ram_percent": ram_percent,
    }


def _build_rewind_queue(
    raw_pre_roll: Optional[list[Any]],
    detection_frame: Optional[np.ndarray],
    detection_ts: Optional[str],
    max_pre_roll_frames: int,
) -> deque[tuple[np.ndarray, Optional[str]]]:
    """Construye la cola inicial [pre-roll..., T0] sin copiar en vano ni incluir frames inválidos."""
    rewind_queue: deque[tuple[np.ndarray, Optional[str]]] = deque()
    if not raw_pre_roll or max_pre_roll_frames <= 0:
        return rewind_queue

    for item in list(raw_pre_roll)[-max_pre_roll_frames:]:
        if hasattr(item, "frame"):
            frame = getattr(item, "frame", None)
            ts = getattr(item, "captured_at", None)
        elif isinstance(item, tuple) and len(item) == 2:
            frame, ts = item
        else:
            frame, ts = item, None

        if isinstance(frame, np.ndarray) and frame.size > 0:
            rewind_queue.append((frame, str(ts) if ts else None))

    if rewind_queue and isinstance(detection_frame, np.ndarray) and detection_frame.size > 0:
        rewind_queue.append((detection_frame, str(detection_ts) if detection_ts else None))

    return rewind_queue


class BurstSender:
    """Envía ráfagas HD (1 FPS x 15s) y heartbeats hacia central_server con respaldo offline."""

    def __init__(
        self,
        settings: Optional[EdgeSettings] = None,
        queue_manager: Optional[OfflineQueueManager] = None,
        http_session: Optional[requests.Session] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
    ) -> None:
        self.settings = settings or load_settings()
        self.http_session = http_session or requests.Session()
        self.queue_manager = queue_manager or OfflineQueueManager(
            settings=self.settings,
            http_session=self.http_session,
        )
        self._sleep_fn = sleep_fn or time.sleep

    def send_burst(
        self,
        detection: HumanDetectionResult,
        hd_frame_provider: Callable[[], Optional[np.ndarray]],
        person_presence_fn: Callable[[np.ndarray], tuple[bool, float, Optional[list[int]]]],
        pre_roll_frames: Optional[list[Any]] = None,
    ) -> dict[str, Any]:
        """Registra evento humano y transmite ráfaga HD (pre-roll + T0 + en vivo) con cierre controlado."""
        raw_uuid = detection.client_event_uuid
        safe_uuid = raw_uuid
        self.queue_manager.mark_in_flight(raw_uuid)
        try:
            safe_uuid = self.queue_manager.enqueue_detection(detection)
            if safe_uuid != raw_uuid:
                self.queue_manager.mark_in_flight(safe_uuid)
            event_payload = {
                "client_event_uuid": safe_uuid,
                "device_id": self.settings.edge_device_id,
                "camera_channel": int(detection.channel),
                "detected_at": detection.detected_at,
                "confidence": round(float(detection.confidence), 4),
                "bbox": list(detection.bbox),
                "model": detection.model_name,
            }

            remote_event_id: Optional[str] = None
            queued_offline = False
            try:
                remote_event_id = self.queue_manager.post_event(event_payload)
                mark_event_synced(safe_uuid, remote_event_id, db_path=self.queue_manager.db_path)
            except Exception as exc:
                queued_offline = True
                mark_event_failed(safe_uuid, str(exc), db_path=self.queue_manager.db_path)
                logger.warning("central_server sin respuesta al crear evento %s: %s", safe_uuid, exc)

            fps = max(1, int(self.settings.burst_fps))
            min_frames = min(
                MAX_BURST_FRAMES_LIMIT,
                max(1, int(self.settings.burst_duration_seconds) * fps),
            )
            max_duration = int(
                getattr(
                    self.settings,
                    "burst_max_duration_seconds",
                    max(60, int(self.settings.burst_duration_seconds))
                    if int(self.settings.burst_duration_seconds) >= 15
                    else int(self.settings.burst_duration_seconds),
                )
            )
            max_frames = min(
                MAX_BURST_FRAMES_LIMIT,
                max(min_frames, max_duration * fps),
            )
            empty_streak_target = max(1, int(getattr(self.settings, "burst_empty_streak_to_close", 3)))
            pre_roll_seconds = max(0, int(getattr(self.settings, "burst_pre_roll_seconds", 3)))
            raw_pre_roll = (
                pre_roll_frames
                if pre_roll_frames is not None
                else getattr(detection, "pre_roll_frames", None)
            )
            rewind_queue = _build_rewind_queue(
                raw_pre_roll=raw_pre_roll,
                detection_frame=detection.frame,
                detection_ts=detection.detected_at or None,
                max_pre_roll_frames=pre_roll_seconds * fps,
            )
            interval = 1.0 / fps
            frames_sent = 0
            frames_queued = 0
            early_exit = False
            extended_series = False
            capped_by_max_frames = False
            consecutive_no_human = 0

            for seq in range(1, max_frames + 1):
                iter_started = time.monotonic()
                preset_captured_at: Optional[str] = None
                from_rewind = False
                if rewind_queue:
                    frame, preset_captured_at = rewind_queue.popleft()
                    from_rewind = True
                else:
                    frame = hd_frame_provider()
                    if frame is None:
                        frame = detection.frame

                if frame is None:
                    logger.warning(
                        "Sin frame HD disponible en secuencia %d/%d para evento %s",
                        seq,
                        max_frames,
                        safe_uuid,
                    )
                    break

                person_present, frame_conf, frame_bbox = person_presence_fn(frame)
                if person_present:
                    consecutive_no_human = 0
                else:
                    consecutive_no_human += 1

                if seq < min_frames:
                    is_final = False
                elif seq == min_frames:
                    is_final = (not person_present) or (seq >= max_frames)
                else:
                    is_final = (consecutive_no_human >= empty_streak_target) or (seq >= max_frames)

                captured_at = preset_captured_at or datetime.now(timezone.utc).isoformat()

                frame_id, spool_path = self.queue_manager.save_and_enqueue_frame(
                    client_event_uuid=safe_uuid,
                    sequence_number=seq,
                    frame=frame,
                    captured_at=captured_at,
                    person_present=person_present,
                    is_final=is_final,
                    bbox=frame_bbox,
                    confidence=frame_conf,
                )

                if remote_event_id is not None:
                    try:
                        self.queue_manager.post_frame(
                            remote_event_id=remote_event_id,
                            sequence_number=seq,
                            file_path=spool_path,
                            captured_at=captured_at,
                            person_present=person_present,
                            is_final=is_final,
                        )
                        mark_frame_sent_and_cleanup(
                            frame_id,
                            remove_file=True,
                            db_path=self.queue_manager.db_path,
                            spool_dir=self.queue_manager.spool_dir,
                        )
                        frames_sent += 1
                    except Exception as exc:
                        queued_offline = True
                        frames_queued += 1
                        remote_event_id = None
                        mark_frame_failed(frame_id, str(exc), db_path=self.queue_manager.db_path)
                        logger.warning(
                            "Fallo envío frame %d (%s); conmutando resto de serie a spool offline.",
                            seq,
                            exc,
                        )
                else:
                    frames_queued += 1

                if is_final:
                    early_exit = bool(not person_present and seq <= min_frames)
                    extended_series = bool(seq > min_frames)
                    capped_by_max_frames = bool(
                        seq >= max_frames
                        and (
                            person_present
                            or (seq > min_frames and consecutive_no_human < empty_streak_target)
                        )
                    )
                    break

                if self._sleep_fn is time.sleep:
                    if not from_rewind:
                        remaining = interval - (time.monotonic() - iter_started)
                        if remaining > 0:
                            self._sleep_fn(remaining)
                else:
                    self._sleep_fn(interval)

            safe_diag_call(
                getattr(self.queue_manager, "diag_state", None),
                "record_burst_completed",
                channel=int(detection.channel),
                client_event_uuid=safe_uuid,
                frames_sent=frames_sent,
                frames_queued=frames_queued,
                early_exit=early_exit,
            )
            return {
                "client_event_uuid": safe_uuid,
                "remote_event_id": remote_event_id,
                "frames_sent": frames_sent,
                "frames_queued": frames_queued,
                "early_exit": early_exit,
                "extended_series": extended_series,
                "capped_by_max_frames": capped_by_max_frames,
                "consecutive_no_human": consecutive_no_human,
                "queued_offline": queued_offline,
            }
        finally:
            self.queue_manager.unmark_in_flight(raw_uuid)
            if safe_uuid != raw_uuid:
                self.queue_manager.unmark_in_flight(safe_uuid)

    def send_heartbeat(
        self,
        cameras_online: list[int],
        cameras_offline: list[int],
        telemetry_fn: Optional[Callable[[], dict[str, float]]] = None,
        timeout: float = 5.0,
    ) -> bool:
        """Envía telemetría de salud del nodo Edge cada 60s hacia central_server."""
        metrics = (telemetry_fn or collect_device_telemetry)()
        payload = {
            "device_id": self.settings.edge_device_id,
            "cpu_temp_c": float(metrics.get("cpu_temp_c", 0.0)),
            "cpu_percent": float(metrics.get("cpu_percent", 0.0)),
            "ram_percent": float(metrics.get("ram_percent", 0.0)),
            "cameras_online": [int(c) for c in cameras_online],
            "cameras_offline": [int(c) for c in cameras_offline],
        }
        url = f"{self.settings.central_api_url}/api/v1/devices/heartbeat"
        headers = build_device_auth_headers(self.settings.edge_device_id, self.settings.edge_api_key)
        try:
            with self.queue_manager._http_lock:
                resp = self.http_session.post(url, headers=headers, json=payload, timeout=timeout)
            ok = resp.status_code in (200, 201, 204)
            safe_diag_call(
                getattr(self.queue_manager, "diag_state", None),
                "record_central_result",
                url=self.settings.central_api_url,
                reachable=ok,
                status_code=resp.status_code,
                error=None if ok else f"HTTP {resp.status_code}",
            )
            return ok
        except requests.RequestException as exc:
            logger.debug("Heartbeat sin respuesta de central_server: %s", exc)
            safe_diag_call(
                getattr(self.queue_manager, "diag_state", None),
                "record_central_result",
                url=self.settings.central_api_url,
                reachable=False,
                status_code=None,
                error=str(exc),
            )
            return False

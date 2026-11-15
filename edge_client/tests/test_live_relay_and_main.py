from __future__ import annotations

from pathlib import Path

import numpy as np

from src.capture.rtsp_reader import RTSPReader
from src.config.settings import load_settings
from src.health_server import build_health_payload
from src.main import EdgeClientOrchestrator
from src.storage.sqlite_db import get_connection, run_edge_migrations
from src.transport.burst_sender import BurstSender
from src.transport.live_relay import LiveStreamRelay
from src.transport.offline_queue import OfflineQueueManager
from src.vision.motion_filter import MotionFilter
from src.vision.yolo_worker import DetectionBox, YOLOWorker


def _static_frame(val: int = 40) -> np.ndarray:
    return np.full((240, 320, 3), val, dtype=np.uint8)


def _moving_frame(x: int = 50, y: int = 50) -> np.ndarray:
    frame = _static_frame(40)
    frame[y : y + 110, x : x + 90] = (230, 230, 230)
    return frame


def test_live_stream_relay_idle_by_default_and_respects_commands_and_ttl():
    clock = [1000.0]
    pushed: list[tuple[int, int]] = []
    settings = load_settings({"EDGE_DEVICE_ID": "rpi5-001"})

    relay = LiveStreamRelay(
        settings=settings,
        frame_sink=lambda ch, jpg: pushed.append((ch, len(jpg))),
        time_fn=lambda: clock[0],
    )

    # En reposo: 0 tráfico saliente
    assert relay.is_active() is False
    assert relay.push_frame(1, _static_frame()) is False
    assert pushed == []

    # Comando START_LIVE activa canal 1 con TTL 10s
    relay.handle_command({"action": "START_LIVE", "camera_channel": 1, "ttl_seconds": 10})
    assert relay.is_active(channel=1) is True
    assert relay.is_active(channel=2) is False
    assert relay.push_frame(2, _static_frame()) is False
    assert relay.push_frame(1, _static_frame()) is True
    assert len(pushed) == 1

    # Expiración de TTL detiene el relay automáticamente
    clock[0] += 11.0
    assert relay.is_active(channel=1) is False
    assert relay.push_frame(1, _static_frame()) is False
    assert len(pushed) == 1

    # Comando STOP_LIVE detiene el relay inmediatamente
    relay.handle_command({"action": "START_LIVE", "camera_channel": 4, "ttl_seconds": 60})
    assert relay.is_active(channel=4) is True
    relay.handle_command({"action": "STOP_LIVE"})
    assert relay.is_active() is False

    # Comandos inválidos rechazados y TTL acotado a <= 300s
    assert relay.handle_command({"action": "START_LIVE", "camera_channel": "bad"}) is False
    assert relay.handle_command({"action": "START_LIVE", "camera_channel": 0}) is False
    assert relay.handle_command({"action": "START_LIVE", "camera_channel": 2, "ttl_seconds": 99999}) is True
    clock[0] += 301.0
    assert relay.is_active(channel=2) is False


def test_health_payload_supports_both_webcam_dev_and_rtsp_prod(tmp_path: Path):
    db_path = tmp_path / "edge.db"
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir(parents=True, exist_ok=True)
    run_edge_migrations(db_path)

    # Modo Webcam de desarrollo (sin RTSP_HOSTNAME/USER/PASS)
    code_cam, payload_cam = build_health_payload(
        env={"CENTRAL_API_URL": "http://localhost:8000", "MODEL_NAME": "yolo11n.pt"},
        db_path=db_path,
        spool_dir=spool_dir,
    )
    assert code_cam == 200
    assert payload_cam["status"] is True
    assert payload_cam["critical_env"]["webcam_fallback"] is True
    assert payload_cam["critical_env"]["video_source"] is True

    # Modo RTSP Dahua completo
    code_rtsp, payload_rtsp = build_health_payload(
        env={
            "RTSP_HOSTNAME": "192.168.1.100",
            "RTSP_USER": "admin",
            "RTSP_PASS": "secret",
            "CENTRAL_API_URL": "http://central_server:8000",
            "MODEL_NAME": "yolo11n.pt",
        },
        db_path=db_path,
        spool_dir=spool_dir,
    )
    assert code_rtsp == 200
    assert payload_rtsp["status"] is True
    assert payload_rtsp["critical_env"]["webcam_fallback"] is False
    assert payload_rtsp["critical_env"]["video_source"] is True

    # Sin CENTRAL_API_URL debe reportar 503
    code_bad, payload_bad = build_health_payload(
        env={},
        db_path=db_path,
        spool_dir=spool_dir,
    )
    assert code_bad == 503
    assert payload_bad["status"] is False


def test_orchestrator_end_to_end_motion_to_yolo_to_burst(tmp_path: Path):
    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    suggestions_dir = tmp_path / "suggestions"
    run_edge_migrations(db_path)

    settings = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "dev-webcam-001",
            "EDGE_API_KEY": "key",
            "RTSP_CAMS": "1",
            "BURST_DURATION_SECONDS": "2",
            "BURST_FPS": "1",
            "YOLO_BURST_FRAMES": "2",
            "SAVE_LOCAL_SUGGESTIONS": "true",
            "EDGE_SUGGESTIONS_DIR": str(suggestions_dir),
        }
    )

    class FakeResp:
        def __init__(self, status_code: int, body: dict):
            self.status_code = status_code
            self._body = body
            self.text = ""

        def json(self):
            return self._body

    class FakeSession:
        def __init__(self):
            self.posts = []

        def post(self, url, **kwargs):
            self.posts.append(url)
            if url.endswith("/api/v1/events"):
                return FakeResp(201, {"event_id": "evt-e2e-1"})
            return FakeResp(201, {"ok": True})

    class SequenceCapture:
        def __init__(self, frames):
            self._frames = list(frames)
            self._opened = True

        def isOpened(self):
            return self._opened

        def read(self):
            if not self._frames:
                return True, _moving_frame(x=130, y=50)
            return True, self._frames.pop(0)

        def release(self):
            self._opened = False

    session = FakeSession()
    frames_seq = [_static_frame()] * 5 + [_moving_frame(x=40), _moving_frame(x=80)]
    reader = RTSPReader(channel=1, settings=settings, capture_factory=lambda _: SequenceCapture(frames_seq))
    motion_filter = MotionFilter(
        channel=1,
        area_minima=1500,
        debounce_seconds=4.0,
        burst_size=2,
        resize=(320, 240),
    )
    queue_mgr = OfflineQueueManager(
        settings=settings,
        db_path=db_path,
        spool_dir=spool_dir,
        suggestions_dir=suggestions_dir,
        http_session=session,
    )
    sender = BurstSender(
        settings=settings,
        queue_manager=queue_mgr,
        http_session=session,
        sleep_fn=lambda _: None,
    )
    worker = YOLOWorker(
        settings=settings,
        predictor=lambda frame: [
            DetectionBox(cls_id=0, cls_name="person", confidence=0.91, bbox=[40, 50, 130, 160])
        ],
    )

    orchestrator = EdgeClientOrchestrator(
        settings=settings,
        readers={1: reader},
        motion_filters={1: motion_filter},
        yolo_worker=worker,
        burst_sender=sender,
        queue_manager=queue_mgr,
    )

    for _ in range(len(frames_seq)):
        orchestrator.step_channel(1)

    # Procesar ráfaga encolada en YOLO -> dispara ráfaga de 2 frames HD
    result = worker.process_next(timeout=0.5)
    assert result is not None
    assert result.human_confirmed is True

    assert any(url.endswith("/api/v1/events") for url in session.posts)
    assert len([url for url in session.posts if "/frames" in url]) == 2
    assert (suggestions_dir / result.client_event_uuid / "meta.json").is_file()

    with get_connection(db_path) as conn:
        row = conn.execute("SELECT status FROM pending_events").fetchone()
        assert row["status"] == "COMPLETED"


def test_orchestrator_sends_zero_http_requests_for_non_human_motion(tmp_path: Path):
    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    run_edge_migrations(db_path)

    settings = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "dev-webcam-001",
            "EDGE_API_KEY": "key",
            "RTSP_CAMS": "1",
            "YOLO_BURST_FRAMES": "2",
            "SAVE_LOCAL_SUGGESTIONS": "false",
        }
    )

    class SpySession:
        def __init__(self):
            self.posts = []

        def post(self, url, **kwargs):
            self.posts.append(url)
            raise AssertionError("No debería enviar HTTP cuando no hay humano")

    class SeqCapture:
        def __init__(self, frames):
            self._frames = list(frames)

        def isOpened(self):
            return True

        def read(self):
            return (True, self._frames.pop(0)) if self._frames else (True, _static_frame())

        def release(self):
            pass

    session = SpySession()
    frames_seq = [_static_frame()] * 5 + [_moving_frame(x=40), _moving_frame(x=80)]
    reader = RTSPReader(channel=1, settings=settings, capture_factory=lambda _: SeqCapture(frames_seq))
    motion_filter = MotionFilter(
        channel=1,
        area_minima=1500,
        debounce_seconds=4.0,
        burst_size=2,
        resize=(320, 240),
    )
    queue_mgr = OfflineQueueManager(
        settings=settings,
        db_path=db_path,
        spool_dir=spool_dir,
        http_session=session,
    )
    sender = BurstSender(
        settings=settings,
        queue_manager=queue_mgr,
        http_session=session,
        sleep_fn=lambda _: None,
    )
    worker = YOLOWorker(
        settings=settings,
        predictor=lambda frame: [
            DetectionBox(cls_id=16, cls_name="dog", confidence=0.92, bbox=[40, 50, 120, 140])
        ],
    )
    orchestrator = EdgeClientOrchestrator(
        settings=settings,
        readers={1: reader},
        motion_filters={1: motion_filter},
        yolo_worker=worker,
        burst_sender=sender,
        queue_manager=queue_mgr,
    )

    for _ in range(len(frames_seq)):
        orchestrator.step_channel(1)

    res = worker.process_next(timeout=0.5)
    assert res is not None
    assert res.human_confirmed is False
    assert session.posts == []


def test_orchestrator_prevents_parallel_fragmented_events_and_enforces_cooldown(tmp_path: Path):
    """Una cámara con evento activo o cooldown no abre múltiples eventos paralelos ni fragmentados."""
    import threading

    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    run_edge_migrations(db_path)

    clock = [100.0]
    settings = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "dev-webcam-001",
            "EDGE_API_KEY": "key",
            "RTSP_CAMS": "1,4",
            "BURST_DURATION_SECONDS": "2",
            "BURST_FPS": "1",
            "CAMERA_COOLDOWN_SECONDS": "6.0",
            "CAMERA_MAX_CAP_COOLDOWN_SECONDS": "20.0",
            "SAVE_LOCAL_SUGGESTIONS": "false",
        }
    )

    class FakeResp:
        def __init__(self, status_code: int, body: dict):
            self.status_code = status_code
            self._body = body
            self.text = ""

        def json(self):
            return self._body

    class FakeSession:
        def __init__(self):
            self.events_created: list[dict] = []

        def post(self, url, json=None, **kwargs):
            if url.endswith("/api/v1/events"):
                self.events_created.append(json or {})
                return FakeResp(201, {"event_id": f"evt-{len(self.events_created)}"})
            return FakeResp(201, {"ok": True})

    class DummyCapture:
        def isOpened(self):
            return True

        def read(self):
            return True, _moving_frame()

        def release(self):
            pass

    entered_burst = threading.Event()
    release_burst = threading.Event()
    sleep_calls = [0]

    def blocking_sleep(_):
        sleep_calls[0] += 1
        if sleep_calls[0] == 1:
            entered_burst.set()
            release_burst.wait(timeout=3.0)

    session = FakeSession()
    queue_mgr = OfflineQueueManager(
        settings=settings,
        db_path=db_path,
        spool_dir=spool_dir,
        http_session=session,
    )
    sender = BurstSender(
        settings=settings,
        queue_manager=queue_mgr,
        http_session=session,
        sleep_fn=blocking_sleep,
    )
    readers = {
        ch: RTSPReader(channel=ch, settings=settings, capture_factory=lambda _: DummyCapture())
        for ch in (1, 4)
    }
    motion_filters = {
        ch: MotionFilter(channel=ch, area_minima=1500, debounce_seconds=0.0, burst_size=2, time_fn=lambda: clock[0])
        for ch in (1, 4)
    }
    # Simula salida normal de escena (humana presente en frame 1, ausente al cerrar en frame 2)
    single_eval_calls = [0]

    def normal_exit_predictor(frame):
        single_eval_calls[0] += 1
        if single_eval_calls[0] == 1:
            return [DetectionBox(cls_id=0, cls_name="person", confidence=0.90, bbox=[20, 20, 120, 220])]
        return []

    worker = YOLOWorker(
        settings=settings,
        predictor=normal_exit_predictor,
    )
    orchestrator = EdgeClientOrchestrator(
        settings=settings,
        readers=readers,
        motion_filters=motion_filters,
        yolo_worker=worker,
        burst_sender=sender,
        queue_manager=queue_mgr,
    )
    orchestrator._time_fn = lambda: clock[0]

    from concurrent.futures import ThreadPoolExecutor
    from src.vision.yolo_worker import HumanDetectionResult

    orchestrator._started = True
    orchestrator._burst_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="test-burst")
    try:
        det_cam4_first = HumanDetectionResult(
            channel=4,
            human_confirmed=True,
            confidence=0.90,
            bbox=[10, 10, 80, 180],
            model_name="yolo11n",
            detected_at="2026-11-14T19:00:00Z",
            client_event_uuid="11111111-1111-4111-8111-111111111111",
            frame=_moving_frame(),
        )
        det_cam4_dup = HumanDetectionResult(
            channel=4,
            human_confirmed=True,
            confidence=0.92,
            bbox=[15, 15, 85, 185],
            model_name="yolo11n",
            detected_at="2026-11-14T19:00:01Z",
            client_event_uuid="22222222-2222-4222-8222-222222222222",
            frame=_moving_frame(),
        )
        det_cam1_parallel = HumanDetectionResult(
            channel=1,
            human_confirmed=True,
            confidence=0.88,
            bbox=[10, 10, 70, 170],
            model_name="yolo11n",
            detected_at="2026-11-14T19:00:01Z",
            client_event_uuid="33333333-3333-4333-8333-333333333333",
            frame=_moving_frame(),
        )

        orchestrator._on_human_confirmed(det_cam4_first)
        assert entered_burst.wait(timeout=2.0) is True
        assert orchestrator.is_channel_busy(4) is True
        assert orchestrator.get_active_event_uuid(4) == "11111111-1111-4111-8111-111111111111"

        # Segundo evento sobre la misma cámara 4 mientras está activa debe descartarse
        orchestrator._on_human_confirmed(det_cam4_dup)
        assert orchestrator.get_active_event_uuid(4) == "11111111-1111-4111-8111-111111111111"

        # Mientras la cámara 4 está activa, step_channel(4) no debe encolar ráfagas nuevas a YOLO
        motion_filters[4]._collecting_burst = True
        motion_filters[4]._burst_buffer = [_moving_frame()]
        assert orchestrator.step_channel(4) is True
        assert worker._queue.qsize() == 0

        # Otra cámara independiente (canal 1) sí puede iniciar su propio evento en paralelo
        orchestrator._on_human_confirmed(det_cam1_parallel)
        assert orchestrator.is_channel_busy(1) is True

        release_burst.set()
        orchestrator.wait_pending_bursts(timeout=3.0)

        assert orchestrator.is_channel_busy(4) is False
        assert orchestrator.is_channel_in_cooldown(4) is True

        # Dentro del cooldown (6s) la cámara 4 sigue ignorando nuevas confirmaciones
        clock[0] += 3.0
        assert orchestrator.is_channel_in_cooldown(4) is True
        orchestrator._on_human_confirmed(det_cam4_dup)
        assert len([e for e in session.events_created if e["camera_channel"] == 4]) == 1

        # Pasado el cooldown, la cámara 4 vuelve a aceptar un evento nuevo
        clock[0] += 4.0
        assert orchestrator.is_channel_in_cooldown(4) is False
        orchestrator._on_human_confirmed(det_cam4_dup)
        orchestrator.wait_pending_bursts(timeout=3.0)
        assert len([e for e in session.events_created if e["camera_channel"] == 4]) == 2

        # También si una cámara llega al tope duro (tránsito continuo), aplica cooldown extendido (20s)
        orchestrator._release_camera_event(
            channel=1,
            client_event_uuid=det_cam1_parallel.client_event_uuid,
            capped_by_max_frames=True,
        )
        assert orchestrator.is_channel_in_cooldown(1) is True
        clock[0] += 10.0
        assert orchestrator.is_channel_in_cooldown(1) is True
        clock[0] += 11.0
        assert orchestrator.is_channel_in_cooldown(1) is False
    finally:
        release_burst.set()
        orchestrator._burst_executor.shutdown(wait=True, cancel_futures=False)
        orchestrator._burst_executor = None


def test_orchestrator_injects_preroll_frames_into_burst_and_clears_on_release(tmp_path: Path):
    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    suggestions_dir = tmp_path / "suggestions"
    run_edge_migrations(db_path)

    clock = [1000.0]
    settings = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "dev-preroll-001",
            "EDGE_API_KEY": "key-orch",
            "RTSP_CAMS": "1",
            "BURST_DURATION_SECONDS": "15",
            "BURST_MAX_DURATION_SECONDS": "60",
            "BURST_PRE_ROLL_SECONDS": "3",
            "BURST_EMPTY_STREAK_TO_CLOSE": "3",
            "BURST_FPS": "1",
            "YOLO_BURST_FRAMES": "2",
            "SAVE_LOCAL_SUGGESTIONS": "true",
            "EDGE_SUGGESTIONS_DIR": str(suggestions_dir),
        }
    )

    class FakeResp:
        def __init__(self, status_code: int, body: dict):
            self.status_code = status_code
            self._body = body
            self.text = ""

        def json(self):
            return self._body

    class FakeSession:
        def __init__(self):
            self.frame_posts = []

        def post(self, url, **kwargs):
            if url.endswith("/api/v1/events"):
                return FakeResp(201, {"event_id": "evt-preroll-1"})
            if "/frames" in url:
                self.frame_posts.append(kwargs.get("data", {}))
            return FakeResp(201, {"ok": True})

    def scene_frame(marker: int, with_person_box: bool = False) -> np.ndarray:
        frame = np.full((240, 320, 3), 40, dtype=np.uint8)
        frame[0:2, 0:2] = marker  # marcador mínimo (4 px < area_minima=1500)
        if with_person_box:
            frame[50:170, 80:180] = (230, 230, 230)
        return frame

    frames_seq = [
        scene_frame(10),  # t=999  -> calentamiento MOG2, luego evictado
        scene_frame(20),  # t=1000 -> será evictado por los 3 siguientes segundos
        scene_frame(30),  # t=1001 -> T-3s
        scene_frame(40),  # t=1002 -> T-2s
        scene_frame(50),  # t=1003 -> T-1s
        scene_frame(60, with_person_box=True),  # t=1003.2 -> inicia movimiento
        scene_frame(70, with_person_box=True),  # t=1003.4 -> dispara burst_ready (T0)
    ]

    class SeqCap:
        def __init__(self, seq):
            self._seq = list(seq)

        def isOpened(self):
            return True

        def read(self):
            if self._seq:
                return True, self._seq.pop(0)
            return True, scene_frame(160)

        def release(self):
            pass

    session = FakeSession()
    reader = RTSPReader(channel=1, settings=settings, capture_factory=lambda _: SeqCap(frames_seq))
    motion_filter = MotionFilter(
        channel=1,
        area_minima=1500,
        debounce_seconds=0.0,
        burst_size=2,
        resize=(320, 240),
        time_fn=lambda: clock[0],
    )
    queue_mgr = OfflineQueueManager(
        settings=settings,
        db_path=db_path,
        spool_dir=spool_dir,
        suggestions_dir=suggestions_dir,
        http_session=session,
    )
    sender = BurstSender(
        settings=settings,
        queue_manager=queue_mgr,
        http_session=session,
        sleep_fn=lambda _: None,
    )

    def box_aware_predictor(frame: np.ndarray):
        # Detecta humano únicamente cuando está la caja brillante (media >= 58 y <= 120)
        if float(frame.max()) >= 220.0:
            return [DetectionBox(cls_id=0, cls_name="person", confidence=0.90, bbox=[80, 50, 180, 170])]
        return []

    worker = YOLOWorker(settings=settings, predictor=box_aware_predictor)
    orchestrator = EdgeClientOrchestrator(
        settings=settings,
        readers={1: reader},
        motion_filters={1: motion_filter},
        yolo_worker=worker,
        burst_sender=sender,
        queue_manager=queue_mgr,
    )
    orchestrator._time_fn = lambda: clock[0]

    # Pasos 1..5: 1 frame cada segundo (5 frames calentamiento MOG2) -> retiene últimos 3 (T-3s, T-2s, T-1s)
    for ts in (999.0, 1000.0, 1001.0, 1002.0, 1003.0):
        clock[0] = ts
        assert orchestrator.step_channel(1) is True

    assert len(orchestrator.preroll_buffers[1]) == 3

    # Pasos 5..6: llega humano rápido dentro del siguiente segundo y dispara burst_ready
    clock[0] = 1003.2
    orchestrator.step_channel(1)
    clock[0] = 1003.4
    orchestrator.step_channel(1)

    res = worker.process_next(timeout=0.5)
    assert res is not None
    assert res.human_confirmed is True
    assert len(res.pre_roll_frames) == 3

    # Se enviaron 15 frames totales (3 pre-roll + T0 + 11 live) y el buffer quedó limpio al liberar cámara
    assert len(session.frame_posts) == 15
    assert session.frame_posts[0]["person_present"] == "false"
    assert session.frame_posts[1]["person_present"] == "false"
    assert session.frame_posts[2]["person_present"] == "false"
    assert session.frame_posts[3]["person_present"] == "true"
    assert session.frame_posts[-1]["sequence_number"] == "15"
    assert session.frame_posts[-1]["is_final"] == "true"
    assert len(orchestrator.preroll_buffers[1]) == 0
    assert orchestrator.is_channel_busy(1) is False


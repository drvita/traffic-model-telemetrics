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


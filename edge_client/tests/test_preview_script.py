from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np

from src.storage.sqlite_db import enqueue_event, enqueue_frame, run_edge_migrations

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def test_preview_loads_sqlite_and_suggestions_and_renders_once(tmp_path: Path):
    import preview_edge_suggestions as preview

    db_path = tmp_path / "edge_buffer.db"
    suggestions_dir = tmp_path / "suggestions"
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir(parents=True, exist_ok=True)
    run_edge_migrations(db_path)

    # Evento 1 en SQLite con frame en spool
    uuid_1 = "evt-spool-001"
    enqueue_event(
        client_event_uuid=uuid_1,
        device_id="dev-mac-001",
        camera_channel=1,
        detected_at="2026-11-14T15:00:00Z",
        confidence=0.89,
        bbox=[80, 40, 220, 340],
        model_name="yolo11n",
        db_path=db_path,
    )
    img = np.full((360, 480, 3), 90, dtype=np.uint8)
    spool_jpg = spool_dir / f"{uuid_1}_seq01.jpg"
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    spool_jpg.write_bytes(buf.tobytes())
    enqueue_frame(
        client_event_uuid=uuid_1,
        sequence_number=1,
        local_file_path=str(spool_jpg),
        captured_at="2026-11-14T15:00:01Z",
        person_present=True,
        is_final=False,
        db_path=db_path,
    )

    # Evento 2 en carpeta suggestions (como tras sincronizarse)
    uuid_2 = "evt-sugg-002"
    ev2_dir = suggestions_dir / uuid_2
    ev2_dir.mkdir(parents=True, exist_ok=True)
    (ev2_dir / "frame_01.jpg").write_bytes(buf.tobytes())
    (ev2_dir / "meta.json").write_text(
        json.dumps(
            {
                "client_event_uuid": uuid_2,
                "device_id": "dev-mac-001",
                "camera_channel": 6,
                "detected_at": "2026-11-14T15:05:00Z",
                "confidence": 0.92,
                "bbox": [50, 30, 180, 290],
                "model": "yolo11n",
                "frames": [
                    {
                        "sequence_number": 1,
                        "file": "frame_01.jpg",
                        "captured_at": "2026-11-14T15:05:01Z",
                        "person_present": True,
                        "is_final": True,
                        "bbox": [50, 30, 180, 290],
                        "confidence": 0.92,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    events = preview.load_suggested_events(db_path=db_path, suggestions_dir=suggestions_dir)
    assert len(events) == 2

    canvas = preview.render_suggestion_dashboard_frame(events, event_idx=0, frame_idx=0)
    assert isinstance(canvas, np.ndarray)
    assert canvas.ndim == 3 and canvas.shape[2] == 3
    assert canvas.shape[0] >= 480 and canvas.shape[1] >= 640

    out_img = tmp_path / "preview_out.jpg"
    preview.run_preview_once(
        db_path=db_path,
        suggestions_dir=suggestions_dir,
        output_path=out_img,
    )
    assert out_img.is_file()
    assert out_img.stat().st_size > 1000


def test_preview_renders_empty_state_cleanly(tmp_path: Path):
    import preview_edge_suggestions as preview

    db_path = tmp_path / "empty.db"
    suggestions_dir = tmp_path / "empty_suggestions"
    run_edge_migrations(db_path)

    events = preview.load_suggested_events(db_path=db_path, suggestions_dir=suggestions_dir)
    assert events == []

    canvas = preview.render_suggestion_dashboard_frame(events)
    assert isinstance(canvas, np.ndarray)
    assert canvas.ndim == 3 and canvas.shape[2] == 3


def test_preview_renders_multicam_grid_for_7_channels(tmp_path: Path):
    import preview_edge_suggestions as preview

    channels = [1, 2, 3, 4, 5, 6, 7]
    active_frame = np.full((240, 320, 3), 85, dtype=np.uint8)
    frames_by_channel = {
        1: active_frame,
        2: active_frame,
        3: None,  # Canal temporalmente desconectado
        4: active_frame,
        5: None,
        6: active_frame,
        7: active_frame,
    }

    grid = preview.render_multicam_grid(
        frames_by_channel=frames_by_channel,
        channels=channels,
        width=840,
        height=720,
        motion_channels=[2, 6],
        human_channels={6: 0.91},
    )
    assert isinstance(grid, np.ndarray)
    assert grid.shape == (720, 840, 3)

    canvas = preview.render_suggestion_dashboard_frame(
        events=[],
        multicam_panel=grid,
        status_msg="Mosaico 7 cams activo",
    )
    assert canvas.shape == (720, 1280, 3)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "USE_WEBCAM=false",
                "RTSP_HOSTNAME=192.168.1.3",
                "RTSP_PORT=554",
                "RTSP_USER=admin",
                "RTSP_PASS=G0nz413zgs.",
                "RTSP_CAMS=1,2,3,4,5,6,7",
            ]
        ),
        encoding="utf-8",
    )
    loaded = preview.load_edge_env(env_file)
    assert preview.is_webcam_configured(loaded) is False
    assert preview.get_configured_channels(loaded) == channels
    url_ch7 = preview.build_dahua_rtsp_url(channel=7, subtype=1, env=loaded)
    assert url_ch7 == "rtsp://admin:G0nz413zgs.@192.168.1.3/cam/realmonitor?channel=7&subtype=1"
    masked = preview.mask_rtsp_url(url_ch7)
    assert "G0nz413zgs." not in masked
    assert masked == "rtsp://admin:***@192.168.1.3/cam/realmonitor?channel=7&subtype=1"


def test_preview_translates_docker_container_spool_paths_and_perimeter_grid(tmp_path: Path):
    import preview_edge_suggestions as preview

    perimeter_channels = [1, 4, 6, 7]
    active_frame = np.full((240, 320, 3), 95, dtype=np.uint8)
    grid = preview.render_multicam_grid(
        frames_by_channel={ch: active_frame for ch in perimeter_channels},
        channels=perimeter_channels,
        width=840,
        height=720,
        motion_channels=[4],
        human_channels={7: 0.88},
    )
    assert isinstance(grid, np.ndarray)
    assert grid.shape == (720, 840, 3)

    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "data" / "spool" / "frames"
    spool_dir.mkdir(parents=True, exist_ok=True)
    run_edge_migrations(db_path)

    ev_uuid = "evt-docker-001"
    enqueue_event(
        client_event_uuid=ev_uuid,
        device_id="dev-docker-001",
        camera_channel=6,
        detected_at="2026-11-14T15:30:00Z",
        confidence=0.87,
        bbox=[40, 20, 140, 220],
        model_name="yolo11n",
        db_path=db_path,
    )
    ok, buf = cv2.imencode(".jpg", active_frame)
    assert ok
    host_jpg = spool_dir / f"{ev_uuid}_seq01.jpg"
    host_jpg.write_bytes(buf.tobytes())

    # Simula ruta grabada dentro del contenedor Docker (/app/data/spool/frames/...)
    enqueue_frame(
        client_event_uuid=ev_uuid,
        sequence_number=1,
        local_file_path=f"/app/data/spool/frames/{ev_uuid}_seq01.jpg",
        captured_at="2026-11-14T15:30:01Z",
        person_present=True,
        is_final=True,
        db_path=db_path,
    )

    events = preview.load_suggested_events(db_path=db_path, suggestions_dir=tmp_path / "none")
    assert len(events) == 1
    assert events[0]["frames"][0]["file_path"] == str(host_jpg.resolve())

    # Seguridad: traversal fuera de allowed_roots debe rechazarse
    assert preview._safe_existing_file_within("/app/../../etc/passwd", [tmp_path]) is None


def test_preview_technician_http_client_and_3_stage_report(tmp_path: Path):
    import preview_edge_suggestions as preview
    from src.diagnostics import DiagnosticState
    from src.health_server import start_health_server

    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool" / "frames"
    suggestions_dir = tmp_path / "suggestions"
    spool_dir.mkdir(parents=True, exist_ok=True)
    suggestions_dir.mkdir(parents=True, exist_ok=True)
    run_edge_migrations(db_path)

    ev_uuid = "evt-tech-check-1"
    enqueue_event(
        client_event_uuid=ev_uuid,
        device_id="rpi5-casa-01",
        camera_channel=6,
        detected_at="2026-11-14T22:10:00+00:00",
        confidence=0.91,
        bbox=[90, 30, 220, 340],
        model_name="yolo11n",
        db_path=db_path,
    )
    frame = np.full((180, 240, 3), 120, dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", frame)
    assert ok
    sugg_ev = suggestions_dir / ev_uuid
    sugg_ev.mkdir(parents=True, exist_ok=True)
    (sugg_ev / "frame_01.jpg").write_bytes(buf.tobytes())

    diag = DiagnosticState(max_events=50)
    diag.init_channels([1, 4, 6, 7])
    diag.record_camera_frame(6)
    diag.record_motion(2, area_px=2100)
    diag.record_yolo_no_human(2, discarded_classes={"dog"})
    diag.record_human_detected(6, 0.91, [90, 30, 220, 340], ev_uuid)
    diag.record_central_result("http://central_server:8000", reachable=False, status_code=404, error="HTTP 404")

    env = {
        "RTSP_HOSTNAME": "192.168.1.3",
        "RTSP_USER": "admin",
        "RTSP_PASS": "hidden",
        "RTSP_CAMS": "1,4,6,7",
        "CENTRAL_API_URL": "http://central_server:8000",
        "EDGE_DEVICE_ID": "rpi5-casa-01",
        "MODEL_NAME": "yolo11n.pt",
        "DIAGNOSTICS_TOKEN": "token-campo-123",
    }

    server = start_health_server(
        host="127.0.0.1",
        port=0,
        env=env,
        db_path=db_path,
        spool_dir=spool_dir,
        suggestions_dir=suggestions_dir,
        diag_state=diag,
    )
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    try:
        report = preview.run_field_diagnostic_report(
            base_url=base_url,
            token="token-campo-123",
        )
        assert report["reachable"] is True
        assert report["health"]["status"] is True
        assert len(report["activity"]["items"]) >= 3
        assert report["queue"]["central"]["reachable"] is False
        assert report["queue"]["queue_summary"]["pending_create"] == 1
        assert report["snapshot_image"] is not None
        assert report["snapshot_image"].shape[0] == 180

        text = preview.format_diagnostic_report_text(report, base_url=base_url)
        assert "ETAPA 1" in text
        assert "ETAPA 2" in text
        assert "ETAPA 3" in text
        assert "cam_2, mov detect, no human" in text
        assert "cam_6, human detect 91%" in text
        assert ev_uuid in text

        canvas = preview.render_field_diagnostic_frame(report=report, base_url=base_url)
        assert isinstance(canvas, np.ndarray)
        assert canvas.shape == (720, 1280, 3)
    finally:
        server.shutdown()
        server.server_close()

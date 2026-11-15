from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

import cv2
import numpy as np

from src.config.settings import load_settings
from src.diagnostics import DiagnosticState
from src.health_server import start_health_server
from src.storage.sqlite_db import enqueue_event, enqueue_frame, mark_event_failed, run_edge_migrations


def test_diagnostic_state_ring_buffer_and_transitions():
    state = DiagnosticState(max_events=5)
    state.init_channels([1, 4, 6, 7])

    # Transición offline -> online solo emite un CAMERA_STATUS
    state.record_camera_frame(4)
    state.record_camera_frame(4)
    state.record_camera_offline(7)

    seq1 = state.record_motion(channel=2, area_px=2450)
    seq2 = state.record_yolo_no_human(channel=2, discarded_classes={"dog", "car"})
    seq3 = state.record_human_detected(
        channel=4,
        confidence=0.892,
        bbox=[100, 40, 260, 380],
        client_event_uuid="evt-human-001",
    )
    seq4 = state.record_burst_completed(
        channel=4,
        client_event_uuid="evt-human-001",
        frames_sent=3,
        frames_queued=12,
        early_exit=True,
    )
    seq5 = state.record_central_result(
        url="http://central_server:8000",
        reachable=False,
        status_code=404,
        error="HTTP 404: Not Found",
        events_synced=0,
        frames_synced=0,
    )

    assert seq1 < seq2 < seq3 < seq4 < seq5

    # Ring buffer limitado a max_events=5 conserva los 5 más recientes
    all_events = state.get_activity(since_id=0, limit=50)
    assert len(all_events["items"]) == 5
    assert all_events["latest_seq_id"] == seq5

    since_seq2 = state.get_activity(since_id=seq2, limit=50)
    types = [ev["type"] for ev in since_seq2["items"]]
    assert types == ["HUMAN_DETECTED", "BURST_COMPLETED", "CENTRAL_SYNC"]

    human_ev = since_seq2["items"][0]
    assert human_ev["summary"] == "cam_4, human detect 89%"
    assert human_ev["details"]["snapshot_url"] == "/api/diagnostics/events/evt-human-001/snapshot.jpg"

    # Validar formato de YOLO_NO_HUMAN usando instancia nueva sin truncar
    state_full = DiagnosticState(max_events=50)
    state_full.record_motion(channel=2, area_px=1800)
    state_full.record_yolo_no_human(channel=2, discarded_classes={"dog"})
    evs = state_full.get_activity(since_id=0, limit=10)["items"]
    assert evs[0]["summary"].startswith("cam_2, mov detect")
    assert "cam_2, mov detect, no human" in evs[1]["summary"]
    assert "dog" in evs[1]["summary"]

    cams = {c["channel"]: c for c in state.get_cameras_snapshot([1, 4, 6, 7])}
    assert cams[4]["online"] is True
    assert cams[7]["online"] is False

    central = state.get_central_snapshot("http://central_server:8000")
    assert central["reachable"] is False
    assert central["last_status_code"] == 404
    assert "404" in str(central["last_error"])


_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_get_json(url: str, headers: dict[str, str] | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with _DIRECT_OPENER.open(req, timeout=3.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def test_diagnostics_http_endpoints_and_token_auth(tmp_path: Path):
    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool" / "frames"
    suggestions_dir = tmp_path / "suggestions"
    spool_dir.mkdir(parents=True, exist_ok=True)
    suggestions_dir.mkdir(parents=True, exist_ok=True)
    run_edge_migrations(db_path)

    ev_uuid = "evt-diag-001"
    enqueue_event(
        client_event_uuid=ev_uuid,
        device_id="rpi5-diag-01",
        camera_channel=4,
        detected_at="2026-11-14T22:00:00+00:00",
        confidence=0.89,
        bbox=[120, 40, 300, 420],
        model_name="yolo11n",
        db_path=db_path,
    )
    mark_event_failed(ev_uuid, "HTTP 404: Not Found", db_path=db_path)

    frame = np.full((120, 160, 3), 140, dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", frame)
    assert ok
    jpg_bytes = buf.tobytes()
    spool_file = spool_dir / f"{ev_uuid}_seq01.jpg"
    spool_file.write_bytes(jpg_bytes)
    enqueue_frame(
        client_event_uuid=ev_uuid,
        sequence_number=1,
        local_file_path=str(spool_file),
        captured_at="2026-11-14T22:00:01+00:00",
        person_present=True,
        is_final=False,
        db_path=db_path,
    )

    diag = DiagnosticState(max_events=50)
    diag.init_channels([1, 4, 6, 7])
    diag.record_camera_frame(4)
    diag.record_human_detected(4, 0.89, [120, 40, 300, 420], ev_uuid)
    diag.record_central_result(
        url="http://central_server:8000",
        reachable=False,
        status_code=404,
        error="HTTP 404",
    )

    env = {
        "RTSP_HOSTNAME": "192.168.1.3",
        "RTSP_USER": "admin",
        "RTSP_PASS": "SuperSecretRtspPass123",
        "RTSP_CAMS": "1,4,6,7",
        "CENTRAL_API_URL": "http://central_server:8000",
        "EDGE_DEVICE_ID": "rpi5-diag-01",
        "EDGE_API_KEY": "SuperSecretApiKey123",
        "MODEL_NAME": "yolo11n.pt",
        "DIAGNOSTICS_ENABLED": "true",
        "DIAGNOSTICS_TOKEN": "TechSecretToken99",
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
    base = f"http://127.0.0.1:{port}"
    try:
        # 1. /health accesible sin token y sin fugar secretos
        code_h, health = _http_get_json(f"{base}/health")
        assert code_h == 200
        assert health["status"] is True
        assert health["config_summary"]["channels"] == [1, 4, 6, 7]
        assert health["config_summary"]["rtsp_host"] == "192.168.1.3"
        rendered_health = json.dumps(health)
        assert "SuperSecretRtspPass123" not in rendered_health
        assert "SuperSecretApiKey123" not in rendered_health
        assert "TechSecretToken99" not in rendered_health
        assert len(health["cameras"]) == 4

        # 2. /api/diagnostics/* exige X-Diagnostics-Token cuando está configurado
        code_noauth, _ = _http_get_json(f"{base}/api/diagnostics/activity?since_id=0")
        assert code_noauth == 401

        auth_headers = {"X-Diagnostics-Token": "TechSecretToken99"}

        # 3. /api/diagnostics/activity con token válido
        code_act, act = _http_get_json(f"{base}/api/diagnostics/activity?since_id=0", headers=auth_headers)
        assert code_act == 200
        assert any(item["type"] == "HUMAN_DETECTED" for item in act["items"])

        # 4. /api/diagnostics/queue
        code_q, queue_data = _http_get_json(f"{base}/api/diagnostics/queue?limit=10", headers=auth_headers)
        assert code_q == 200
        assert queue_data["central"]["reachable"] is False
        assert queue_data["queue_summary"]["pending_create"] == 1
        assert queue_data["queue_summary"]["pending_frames"] == 1
        assert queue_data["events"][0]["client_event_uuid"] == ev_uuid
        assert queue_data["events"][0]["has_snapshot"] is True

        # 5. /api/diagnostics/events/<uuid>/snapshot.jpg válido, inexistente e inválido (path traversal)
        snap_req = urllib.request.Request(
            f"{base}/api/diagnostics/events/{ev_uuid}/snapshot.jpg",
            headers=auth_headers,
        )
        with _DIRECT_OPENER.open(snap_req, timeout=3.0) as resp:
            assert resp.status == 200
            assert resp.headers.get("Content-Type") == "image/jpeg"
            assert len(resp.read()) == len(jpg_bytes)

        code_404, _ = _http_get_json(
            f"{base}/api/diagnostics/events/nonexistent-uuid-999/snapshot.jpg",
            headers=auth_headers,
        )
        assert code_404 == 404

        code_400, _ = _http_get_json(
            f"{base}/api/diagnostics/events/..%2F..%2Fetc%2Fpasswd/snapshot.jpg",
            headers=auth_headers,
        )
        assert code_400 == 400
    finally:
        server.shutdown()
        server.server_close()


def test_diagnostics_token_hidden_in_settings_repr():
    settings = load_settings(
        {
            "EDGE_API_KEY": "secret-api",
            "DIAGNOSTICS_TOKEN": "secret-diag-token",
        }
    )
    rendered = repr(settings)
    assert "secret-api" not in rendered
    assert "secret-diag-token" not in rendered


def test_diagnostics_disabled_403_wrong_token_symlink_escape_and_scrubbing(tmp_path: Path):
    from src.diagnostics import DiagnosticState, resolve_event_snapshot_path, scrub_credentials

    # Scrubbing de credenciales en URLs y trazas
    masked = scrub_credentials("Error conectando a http://svc_user:TopSecretPass@10.0.0.5:8000/api/v1/events")
    assert "TopSecretPass" not in masked
    assert "svc_user" not in masked
    assert "***:***@" in masked

    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool" / "frames"
    suggestions_dir = tmp_path / "suggestions"
    spool_dir.mkdir(parents=True, exist_ok=True)
    suggestions_dir.mkdir(parents=True, exist_ok=True)
    run_edge_migrations(db_path)

    # Symlink escape: snapshot apuntando a archivo externo debe rechazarse
    outside_secret = tmp_path / "outside_secret.jpg"
    outside_secret.write_bytes(b"SECRET_BYTES")
    symlink_ev_dir = suggestions_dir / "evt-symlink-1"
    symlink_ev_dir.mkdir(parents=True, exist_ok=True)
    (symlink_ev_dir / "frame_01.jpg").symlink_to(outside_secret)
    assert resolve_event_snapshot_path("evt-symlink-1", spool_dir=spool_dir, suggestions_dir=suggestions_dir) is None

    # Servidor con token para probar /api/health, token incorrecto y rechazo symlink HTTP
    env_auth = {
        "RTSP_HOSTNAME": "192.168.1.3",
        "RTSP_USER": "admin",
        "RTSP_PASS": "RtspPass!",
        "RTSP_CAMS": "1,4",
        "CENTRAL_API_URL": "http://u:CentralSecret@central_server:8000",
        "DIAGNOSTICS_ENABLED": "true",
        "DIAGNOSTICS_TOKEN": "valid-token",
    }
    diag = DiagnosticState(max_events=20)
    srv = start_health_server(
        host="127.0.0.1",
        port=0,
        env=env_auth,
        db_path=db_path,
        spool_dir=spool_dir,
        suggestions_dir=suggestions_dir,
        diag_state=diag,
    )
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        code_alias, health_alias = _http_get_json(f"{base}/api/health")
        assert code_alias in (200, 503)
        assert "CentralSecret" not in json.dumps(health_alias)

        code_bad, _ = _http_get_json(f"{base}/api/diagnostics/activity", headers={"X-Diagnostics-Token": "wrong"})
        assert code_bad == 401

        code_sym, _ = _http_get_json(
            f"{base}/api/diagnostics/events/evt-symlink-1/snapshot.jpg",
            headers={"X-Diagnostics-Token": "valid-token"},
        )
        assert code_sym == 404
    finally:
        srv.shutdown()
        srv.server_close()

    # DIAGNOSTICS_ENABLED=false bloquea /api/diagnostics/* con 403 pero deja /health vivo
    env_disabled = {
        "CENTRAL_API_URL": "http://central_server:8000",
        "DIAGNOSTICS_ENABLED": "false",
    }
    srv_off = start_health_server(
        host="127.0.0.1",
        port=0,
        env=env_disabled,
        db_path=db_path,
        spool_dir=spool_dir,
        suggestions_dir=suggestions_dir,
        diag_state=diag,
    )
    try:
        base_off = f"http://127.0.0.1:{srv_off.server_address[1]}"
        code_h, _ = _http_get_json(f"{base_off}/health")
        assert code_h in (200, 503)
        code_403_act, _ = _http_get_json(f"{base_off}/api/diagnostics/activity")
        assert code_403_act == 403
        code_403_q, _ = _http_get_json(f"{base_off}/api/diagnostics/queue")
        assert code_403_q == 403
    finally:
        srv_off.shutdown()
        srv_off.server_close()


def test_safe_diag_call_isolates_pipeline_and_nan_confidence():
    from src.diagnostics import DiagnosticState, safe_diag_call

    class _BrokenDiag:
        def record_human_detected(self, **_kwargs):
            raise RuntimeError("diag failure")

    # No debe propagar excepción al pipeline caliente
    assert safe_diag_call(_BrokenDiag(), "record_human_detected", channel=1) is None

    # NaN confidence / area no deben lanzar ValueError/OverflowError
    state = DiagnosticState(max_events=10)
    state.record_motion(channel=1, area_px=float("nan"))
    state.record_human_detected(channel=1, confidence=float("nan"), bbox=[0, 0, 10, 10], client_event_uuid="evt-nan-1")
    items = state.get_activity(since_id=0, limit=10)["items"]
    assert len(items) == 2
    assert items[1]["summary"] == "cam_1, human detect 0%"


def test_resolve_snapshot_prefers_person_present_frame_from_meta_json(tmp_path: Path):
    from src.diagnostics import resolve_event_snapshot_path

    spool_dir = tmp_path / "spool"
    suggestions_dir = tmp_path / "suggestions"
    ev_uuid = "evt-preroll-snap"
    ev_dir = suggestions_dir / ev_uuid
    ev_dir.mkdir(parents=True, exist_ok=True)
    spool_dir.mkdir(parents=True, exist_ok=True)

    f1 = ev_dir / "frame_01.jpg"
    f3 = ev_dir / "frame_03.jpg"
    f1.write_bytes(b"pre-roll-empty")
    f3.write_bytes(b"person-present-frame")

    meta = {
        "client_event_uuid": ev_uuid,
        "frames": [
            {"sequence_number": 1, "file": "frame_01.jpg", "person_present": False},
            {"sequence_number": 2, "file": "frame_02.jpg", "person_present": False},
            {"sequence_number": 3, "file": "frame_03.jpg", "person_present": True},
        ],
    }
    (ev_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

    chosen = resolve_event_snapshot_path(ev_uuid, spool_dir=spool_dir, suggestions_dir=suggestions_dir)
    assert chosen is not None
    assert chosen.name == "frame_03.jpg"

    # Si meta.json tuviera intento de traversal o archivo no-JPEG o estructura no-dict ([]), hace fallback seguro a frame_01.jpg
    for corrupt_payload in (
        json.dumps({"client_event_uuid": ev_uuid, "frames": [{"sequence_number": 1, "file": "../secret.jpg", "person_present": True}]}),
        json.dumps({"client_event_uuid": ev_uuid, "frames": [{"sequence_number": 1, "file": "meta.json", "person_present": True}]}),
        json.dumps(["corrupt", "list"]),
        "null",
    ):
        (ev_dir / "meta.json").write_text(corrupt_payload, encoding="utf-8")
        fallback = resolve_event_snapshot_path(ev_uuid, spool_dir=spool_dir, suggestions_dir=suggestions_dir)
        assert fallback is not None
        assert fallback.name == "frame_01.jpg"

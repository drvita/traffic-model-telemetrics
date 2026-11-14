from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.services.storage import InvalidFrameError, resolve_frame_file_path


def _event_payload(client_event_uuid: str | None = None, device_id: str = "dev-mac-webcam-001", channel: int = 4) -> dict:
    return {
        "client_event_uuid": client_event_uuid or str(uuid.uuid4()),
        "device_id": device_id,
        "camera_channel": channel,
        "detected_at": datetime.now(UTC).isoformat(),
        "confidence": 0.89,
        "bbox": [120, 50, 310, 440],
        "model": "yolo11n",
    }


def test_create_event_auth_and_anti_spoofing(client, device_headers) -> None:
    payload = _event_payload()
    assert client.post("/api/v1/events", json=payload).status_code == 401

    bad_key_headers = {"X-Device-Id": "dev-mac-webcam-001", "X-Api-Key": "wrong-key"}
    assert client.post("/api/v1/events", headers=bad_key_headers, json=payload).status_code == 401

    spoof_payload = _event_payload(device_id="rpi5-cliente-001")
    spoof_resp = client.post("/api/v1/events", headers=device_headers, json=spoof_payload)
    assert spoof_resp.status_code == 403

    # Pruebas de regresión: identificadores no ASCII deben rechazarse de forma limpia sin 500
    non_ascii_cmd_resp = client.get("/api/v1/devices/cámara-ñ/commands", headers=device_headers)
    assert non_ascii_cmd_resp.status_code == 403

    invalid_device_payload = _event_payload(device_id="cámara-ñ")
    invalid_device_resp = client.post("/api/v1/events", headers=device_headers, json=invalid_device_payload)
    assert invalid_device_resp.status_code == 422


def test_create_event_idempotency_and_cross_device_conflict(client, device_headers) -> None:
    event_uuid = str(uuid.uuid4())
    payload = _event_payload(client_event_uuid=event_uuid)

    first = client.post("/api/v1/events", headers=device_headers, json=payload)
    assert first.status_code == 201
    first_data = first.json()
    assert first_data["duplicate"] is False
    # Compatible con _safe_identifier de edge_client (solo [a-zA-Z0-9_-])
    assert re.fullmatch(r"[a-zA-Z0-9_-]+", first_data["event_id"]) is not None

    retry = client.post("/api/v1/events", headers=device_headers, json=payload)
    assert retry.status_code == 200
    assert retry.json()["duplicate"] is True
    assert retry.json()["event_id"] == first_data["event_id"]

    other_headers = {"X-Device-Id": "rpi5-cliente-001", "X-Api-Key": device_headers["X-Api-Key"]}
    other_payload = _event_payload(client_event_uuid=event_uuid, device_id="rpi5-cliente-001")
    conflict = client.post("/api/v1/events", headers=other_headers, json=other_payload)
    assert conflict.status_code == 409


def test_upload_frame_validation_and_tenant_isolation(client, device_headers, valid_jpeg_bytes) -> None:
    ev = client.post("/api/v1/events", headers=device_headers, json=_event_payload()).json()
    event_id = ev["event_id"]
    form = {
        "sequence_number": "1",
        "captured_at": datetime.now(UTC).isoformat(),
        "person_present": "true",
        "is_final": "false",
    }

    # MIME inválido
    bad_mime = client.post(
        f"/api/v1/events/{event_id}/frames",
        headers=device_headers,
        data=form,
        files={"file": ("frame.png", b"\x89PNG\r\n\x1a\n...", "image/png")},
    )
    assert bad_mime.status_code == 415

    # MIME image/jpeg pero magic bytes inválidos
    bad_magic = client.post(
        f"/api/v1/events/{event_id}/frames",
        headers=device_headers,
        data=form,
        files={"file": ("evil.jpg", b"NOT_A_JPEG_FILE", "image/jpeg")},
    )
    assert bad_magic.status_code == 415

    # Archivo demasiado grande (> MAX_FRAME_SIZE_BYTES)
    oversized = b"\xff\xd8\xff" + (b"A" * (get_settings().MAX_FRAME_SIZE_BYTES + 10))
    too_big = client.post(
        f"/api/v1/events/{event_id}/frames",
        headers=device_headers,
        data=form,
        files={"file": ("big.jpg", oversized, "image/jpeg")},
    )
    assert too_big.status_code == 413

    # Otro dispositivo no puede subir frames al evento
    other_headers = {"X-Device-Id": "rpi5-cliente-001", "X-Api-Key": device_headers["X-Api-Key"]}
    forbidden = client.post(
        f"/api/v1/events/{event_id}/frames",
        headers=other_headers,
        data=form,
        files={"file": ("frame.jpg", valid_jpeg_bytes, "image/jpeg")},
    )
    assert forbidden.status_code == 403


def test_burst_15s_no_face_outcome_and_idempotent_retry(
    client, device_headers, operator_headers, valid_jpeg_bytes
) -> None:
    ev = client.post("/api/v1/events", headers=device_headers, json=_event_payload()).json()
    event_id = ev["event_id"]

    for seq in range(1, 16):
        resp = client.post(
            f"/api/v1/events/{event_id}/frames",
            headers=device_headers,
            data={
                "sequence_number": str(seq),
                "captured_at": datetime.now(UTC).isoformat(),
                "person_present": "true",
                "is_final": "true" if seq == 15 else "false",
            },
            files={"file": ("../../etc/passwd.jpg", valid_jpeg_bytes, "image/jpeg")},
        )
        assert resp.status_code == 201
        data = resp.json()
        if seq == 15:
            assert data["ai_decision"]["outcome"] == "NO_FACE_15S"
            assert data["ai_decision"]["priority"] == "HIGH"

    # Reintento idempotente del frame 2
    dup_frame = client.post(
        f"/api/v1/events/{event_id}/frames",
        headers=device_headers,
        data={
            "sequence_number": "2",
            "captured_at": datetime.now(UTC).isoformat(),
            "person_present": "true",
            "is_final": "false",
        },
        files={"file": ("frame.jpg", valid_jpeg_bytes, "image/jpeg")},
    )
    assert dup_frame.status_code == 200
    assert dup_frame.json()["duplicate"] is True

    detail = client.get(f"/api/v1/events/{event_id}", headers=operator_headers)
    assert detail.status_code == 200
    detail_json = detail.json()
    assert detail_json["status"] == "PENDING_REVIEW"
    assert detail_json["outcome"] == "NO_FACE_15S"
    assert detail_json["priority"] == "HIGH"
    assert detail_json["frames_received"] == 15
    assert len(detail_json["frames"]) == 15

    # Descargar frame 1 y validar bytes JPEG
    dl = client.get(f"/api/v1/events/{event_id}/frames/1", headers=operator_headers)
    assert dl.status_code == 200
    assert dl.headers["content-type"].startswith("image/jpeg")
    assert dl.content == valid_jpeg_bytes

    # Registrar veredicto HITL humano
    verdict_resp = client.post(
        f"/api/v1/events/{event_id}/verdict",
        headers=operator_headers,
        json={"verdict": "CONFIRMED_THREAT", "notes": "Sujeto encapuchado junto al portón"},
    )
    assert verdict_resp.status_code == 201
    assert verdict_resp.json()["verdict"] == "CONFIRMED_THREAT"

    list_resp = client.get("/api/v1/events?status=RESOLVED", headers=operator_headers)
    assert list_resp.status_code == 200
    assert list_resp.json()["total"] == 1


def test_early_exit_no_face_outcome(client, device_headers, operator_headers, valid_jpeg_bytes) -> None:
    ev = client.post("/api/v1/events", headers=device_headers, json=_event_payload()).json()
    event_id = ev["event_id"]

    r1 = client.post(
        f"/api/v1/events/{event_id}/frames",
        headers=device_headers,
        data={
            "sequence_number": "1",
            "captured_at": datetime.now(UTC).isoformat(),
            "person_present": "true",
            "is_final": "false",
        },
        files={"file": ("frame1.jpg", valid_jpeg_bytes, "image/jpeg")},
    )
    assert r1.status_code == 201

    r2 = client.post(
        f"/api/v1/events/{event_id}/frames",
        headers=device_headers,
        data={
            "sequence_number": "2",
            "captured_at": datetime.now(UTC).isoformat(),
            "person_present": "false",
            "is_final": "true",
        },
        files={"file": ("frame2.jpg", valid_jpeg_bytes, "image/jpeg")},
    )
    assert r2.status_code == 201
    assert r2.json()["ai_decision"]["outcome"] == "EXITED_NO_FACE"
    assert r2.json()["ai_decision"]["priority"] == "LOW"

    detail = client.get(f"/api/v1/events/{event_id}", headers=operator_headers).json()
    assert detail["status"] == "PENDING_REVIEW"
    assert detail["outcome"] == "EXITED_NO_FACE"
    assert detail["priority"] == "LOW"
    assert detail["person_still_present"] is False


def test_storage_path_traversal_and_symlink_blocked(tmp_path: Path, valid_jpeg_bytes: bytes) -> None:
    storage_dir = tmp_path / "storage"
    storage_dir.mkdir()
    outside = tmp_path / "secret.jpg"
    outside.write_bytes(valid_jpeg_bytes)

    for bad_path in ("../secret.jpg", "/etc/passwd", ""):
        with pytest.raises(InvalidFrameError):
            resolve_frame_file_path(storage_dir, bad_path)

    symlink_path = storage_dir / "link.jpg"
    symlink_path.symlink_to(outside)
    with pytest.raises(InvalidFrameError):
        resolve_frame_file_path(storage_dir, "link.jpg")

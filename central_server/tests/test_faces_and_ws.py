from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from starlette.websockets import WebSocketDisconnect

from app.core.config import get_settings
from app.models.entities import Event, EventFrame
from app.services.redis_queue import CentralBroker, broker
from app.workers.face_pipeline import BiometricONNXPipeline, FaceDetectionOutput
from app.workers.threat_analyzer import (
    evaluate_and_apply_event_decision,
    match_identity_in_db,
)
from app.workers.worker_pool import process_face_eval_message


def _unit_vector(dim_index: int) -> list[float]:
    vec = [0.0] * 512
    vec[dim_index] = 1.0
    return vec


def test_trusted_face_isolation_and_cross_camera_intruder(client, operator_headers, db_session) -> None:
    clients = client.get("/api/v1/clients", headers=operator_headers).json()
    client_a_id = clients[0]["id"]

    client_b = client.post(
        "/api/v1/clients",
        headers=operator_headers,
        json={"code": "CLI-B-999", "name": "Residencia B"},
    ).json()
    client_b_id = client_b["id"]

    # TRUSTED sin client_id debe rechazarse
    bad_trusted = client.post(
        "/api/v1/faces",
        headers=operator_headers,
        json={
            "category": "TRUSTED",
            "display_name": "Sin Tenant",
            "embedding": _unit_vector(0),
        },
    )
    assert bad_trusted.status_code == 422

    # Registrar TRUSTED para Cliente A
    res_a = client.post(
        "/api/v1/faces",
        headers=operator_headers,
        json={
            "client_id": client_a_id,
            "category": "TRUSTED",
            "display_name": "Propietario A",
            "embedding": _unit_vector(10),
        },
    )
    assert res_a.status_code == 201

    # Registrar INTRUDER global
    res_intruder = client.post(
        "/api/v1/faces",
        headers=operator_headers,
        json={
            "client_id": None,
            "category": "INTRUDER",
            "display_name": "Sospechoso Reincidente",
            "embedding": _unit_vector(20),
        },
    )
    assert res_intruder.status_code == 201

    # GET /api/v1/faces sin client_id NO debe exponer rostros TRUSTED
    global_faces = client.get("/api/v1/faces", headers=operator_headers).json()
    assert all(item["category"] != "TRUSTED" for item in global_faces)
    assert client.get("/api/v1/faces?category=TRUSTED", headers=operator_headers).status_code == 400

    # Verificar aislamiento vectorial: embedding(10) coincide en Cliente A, NO en Cliente B
    match_a = asyncio.run(
        match_identity_in_db(db_session, uuid.UUID(client_a_id), _unit_vector(10))
    )
    assert match_a is not None
    assert match_a.identity.category == "TRUSTED"

    match_b = asyncio.run(
        match_identity_in_db(db_session, uuid.UUID(client_b_id), _unit_vector(10))
    )
    assert match_b is None

    # Verificar INTRUDER cross-cámara sí coincide en Cliente B
    match_intruder_b = asyncio.run(
        match_identity_in_db(db_session, uuid.UUID(client_b_id), _unit_vector(20))
    )
    assert match_intruder_b is not None
    assert match_intruder_b.identity.category == "INTRUDER"


def test_ai_decision_states_trusted_intruder_unknown(client, device_headers, operator_headers, db_session, valid_jpeg_bytes) -> None:
    clients = client.get("/api/v1/clients", headers=operator_headers).json()
    client_id = clients[0]["id"]

    # Crear rostro TRUSTED en vector[5]
    client.post(
        "/api/v1/faces",
        headers=operator_headers,
        json={"client_id": client_id, "category": "TRUSTED", "display_name": "Residente", "embedding": _unit_vector(5)},
    )

    ev_resp = client.post(
        "/api/v1/events",
        headers=device_headers,
        json={
            "client_event_uuid": str(uuid.uuid4()),
            "device_id": "dev-mac-webcam-001",
            "camera_channel": 1,
            "detected_at": datetime.now(UTC).isoformat(),
            "confidence": 0.91,
            "bbox": [10, 10, 100, 200],
            "model": "yolo11n",
        },
    )
    event_uuid = uuid.UUID(ev_resp.json()["event_id"])
    frame_resp = client.post(
        f"/api/v1/events/{event_uuid}/frames",
        headers=device_headers,
        data={
            "sequence_number": "1",
            "captured_at": datetime.now(UTC).isoformat(),
            "person_present": "true",
            "is_final": "false",
        },
        files={"file": ("f1.jpg", valid_jpeg_bytes, "image/jpeg")},
    )
    frame_uuid = uuid.UUID(frame_resp.json()["frame_id"])

    event_obj = asyncio.run(db_session.get(Event, event_uuid))
    frame_obj = asyncio.run(db_session.get(EventFrame, frame_uuid))
    decision = asyncio.run(
        evaluate_and_apply_event_decision(
            db=db_session,
            event=event_obj,
            frame=frame_obj,
            face_output=FaceDetectionOutput(
                face_detected=True,
                bbox=[20, 20, 80, 80],
                liveness_score=0.97,
                embedding=_unit_vector(5),
            ),
        )
    )
    assert decision is not None
    assert decision["outcome"] == "TRUSTED_IGNORED"
    assert decision["priority"] == "IGNORED"
    assert event_obj.status == "AUTO_IGNORED_TRUSTED"

    # Un evento ya terminal/identificado no debe degradarse ni sobrescribirse en frames posteriores
    decision_no_override = asyncio.run(
        evaluate_and_apply_event_decision(
            db=db_session,
            event=event_obj,
            frame=frame_obj,
            face_output=FaceDetectionOutput(
                face_detected=True,
                bbox=[20, 20, 80, 80],
                liveness_score=0.95,
                embedding=_unit_vector(99),
            ),
        )
    )
    assert decision_no_override is None
    assert event_obj.status == "AUTO_IGNORED_TRUSTED"
    assert event_obj.outcome == "IDENTIFIED_TRUSTED"
    asyncio.run(db_session.commit())

    # Probar rostro desconocido en evento nuevo -> crea FaceIdentity UNKNOWN
    ev_resp_2 = client.post(
        "/api/v1/events",
        headers=device_headers,
        json={
            "client_event_uuid": str(uuid.uuid4()),
            "device_id": "dev-mac-webcam-001",
            "camera_channel": 1,
            "detected_at": datetime.now(UTC).isoformat(),
            "confidence": 0.90,
            "bbox": [15, 15, 110, 210],
            "model": "yolo11n",
        },
    )
    event_uuid_2 = uuid.UUID(ev_resp_2.json()["event_id"])
    frame_resp_2 = client.post(
        f"/api/v1/events/{event_uuid_2}/frames",
        headers=device_headers,
        data={
            "sequence_number": "1",
            "captured_at": datetime.now(UTC).isoformat(),
            "person_present": "true",
            "is_final": "false",
        },
        files={"file": ("f2.jpg", valid_jpeg_bytes, "image/jpeg")},
    )
    event_obj_2 = asyncio.run(db_session.get(Event, event_uuid_2))
    frame_obj_2 = asyncio.run(db_session.get(EventFrame, uuid.UUID(frame_resp_2.json()["frame_id"])))

    decision_unknown = asyncio.run(
        evaluate_and_apply_event_decision(
            db=db_session,
            event=event_obj_2,
            frame=frame_obj_2,
            face_output=FaceDetectionOutput(
                face_detected=True,
                bbox=[20, 20, 80, 80],
                liveness_score=0.95,
                embedding=_unit_vector(99),
            ),
        )
    )
    assert decision_unknown is not None
    assert decision_unknown["outcome"] == "UNKNOWN_FACE"
    assert decision_unknown["priority"] == "HIGH"


def test_broker_mem_published_is_bounded() -> None:
    local_broker = CentralBroker(force_in_memory=True)
    for idx in range(600):
        asyncio.run(local_broker.publish_operator_event("PING", {"seq": idx}))
    assert len(local_broker._mem_published) == 500
    assert local_broker._mem_published[0]["payload"]["seq"] == 100
    assert local_broker._mem_published[-1]["payload"]["seq"] == 599


def test_worker_processes_enqueued_frame_message(client, device_headers, db_session, valid_jpeg_bytes) -> None:
    ev_id = client.post(
        "/api/v1/events",
        headers=device_headers,
        json={
            "client_event_uuid": str(uuid.uuid4()),
            "device_id": "dev-mac-webcam-001",
            "camera_channel": 1,
            "detected_at": datetime.now(UTC).isoformat(),
            "confidence": 0.85,
            "bbox": [10, 10, 100, 200],
            "model": "yolo11n",
        },
    ).json()["event_id"]
    client.post(
        f"/api/v1/events/{ev_id}/frames",
        headers=device_headers,
        data={
            "sequence_number": "1",
            "captured_at": datetime.now(UTC).isoformat(),
            "person_present": "false",
            "is_final": "true",
        },
        files={"file": ("f1.jpg", valid_jpeg_bytes, "image/jpeg")},
    )
    queued_msg = asyncio.run(broker.dequeue_face_eval(timeout=1))
    assert queued_msg is not None
    assert queued_msg["event_id"] == ev_id

    pipeline = BiometricONNXPipeline(settings=get_settings())
    assert pipeline.is_ready() is False
    asyncio.run(process_face_eval_message(db_session, queued_msg, pipeline, broker, get_settings()))


def test_websocket_operator_auth_and_realtime_events(client, operator_headers, device_headers, valid_jpeg_bytes) -> None:
    # Rechazar WebSocket sin token o token inválido
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect("/ws/operator?token=invalid-jwt"):
            pass
    assert exc_info.value.code == 1008

    token = operator_headers["Authorization"].split(" ", 1)[1]
    with client.websocket_connect(f"/ws/operator?token={token}") as ws:
        ws.send_text("ping")
        assert ws.receive_json() == {"type": "PONG"}

        ev_resp = client.post(
            "/api/v1/events",
            headers=device_headers,
            json={
                "client_event_uuid": str(uuid.uuid4()),
                "device_id": "dev-mac-webcam-001",
                "camera_channel": 6,
                "detected_at": datetime.now(UTC).isoformat(),
                "confidence": 0.92,
                "bbox": [50, 40, 220, 410],
                "model": "yolo11n",
            },
        )
        assert ev_resp.status_code == 201
        event_id = ev_resp.json()["event_id"]

        msg_created = ws.receive_json()
        assert msg_created["type"] == "EVENT_CREATED"
        assert msg_created["payload"]["event_id"] == event_id

        frame_resp = client.post(
            f"/api/v1/events/{event_id}/frames",
            headers=device_headers,
            data={
                "sequence_number": "1",
                "captured_at": datetime.now(UTC).isoformat(),
                "person_present": "false",
                "is_final": "true",
            },
            files={"file": ("f1.jpg", valid_jpeg_bytes, "image/jpeg")},
        )
        assert frame_resp.status_code == 201

        msg_frame = ws.receive_json()
        assert msg_frame["type"] == "EVENT_FRAME_RECEIVED"
        assert msg_frame["payload"]["sequence_number"] == 1

        msg_ai = ws.receive_json()
        assert msg_ai["type"] == "EVENT_AI_DECISION"
        assert msg_ai["payload"]["outcome"] == "EXITED_NO_FACE"

        verdict_resp = client.post(
            f"/api/v1/events/{event_id}/verdict",
            headers=operator_headers,
            json={"verdict": "TRANSIT_BENIGN"},
        )
        assert verdict_resp.status_code == 201

        msg_verdict = ws.receive_json()
        assert msg_verdict["type"] == "EVENT_VERDICT_UPDATED"
        assert msg_verdict["payload"]["verdict"] == "TRANSIT_BENIGN"

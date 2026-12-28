from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.mcp.schemas import (
    CameraStatsOutput,
    EventEvidenceOutput,
    ListCamerasOutput,
    ListRiskEventsOutput,
)

MCP_TEST_KEY = "test-mcp-secret-api-key-123456"


def _mcp_rpc(
    client: TestClient,
    method: str,
    params: dict | None = None,
    *,
    headers: dict[str, str] | None = None,
    req_id: int = 1,
):
    payload: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    return client.post("/mcp", json=payload, headers=headers or {})


def _enable_mcp_key(monkeypatch: pytest.MonkeyPatch, key: str = MCP_TEST_KEY) -> dict[str, str]:
    monkeypatch.setenv("MCP_API_KEY", key)
    get_settings.cache_clear()
    return {"X-MCP-Api-Key": key}


def _create_event_with_frame(
    client: TestClient,
    device_headers: dict[str, str],
    valid_jpeg_bytes: bytes,
    *,
    camera_channel: int = 4,
    detected_at: datetime | None = None,
) -> str:
    ts = (detected_at or datetime.now(UTC)).isoformat()
    create_resp = client.post(
        "/api/v1/events",
        headers=device_headers,
        json={
            "client_event_uuid": str(uuid.uuid4()),
            "device_id": "dev-mac-webcam-001",
            "camera_channel": camera_channel,
            "detected_at": ts,
            "confidence": 0.91,
            "bbox": [10, 20, 100, 200],
            "model": "yolo11n",
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    event_id = create_resp.json()["event_id"]

    frame_resp = client.post(
        f"/api/v1/events/{event_id}/frames",
        headers=device_headers,
        data={
            "sequence_number": "1",
            "captured_at": ts,
            "person_present": "true",
            "is_first": "true",
            "is_final": "true",
        },
        files={"file": ("frame_1.jpg", valid_jpeg_bytes, "image/jpeg")},
    )
    assert frame_resp.status_code == 201, frame_resp.text
    return event_id


def test_mcp_auth_fail_closed_and_headers(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Sin MCP_API_KEY configurada -> 401 fail-closed
    monkeypatch.setenv("MCP_API_KEY", "")
    get_settings.cache_clear()
    resp_unset = _mcp_rpc(client, "tools/list", headers={"X-MCP-Api-Key": "anything"})
    assert resp_unset.status_code == 401

    # Con clave configurada: sin header -> 401, clave incorrecta -> 401
    mcp_headers = _enable_mcp_key(monkeypatch)
    assert _mcp_rpc(client, "tools/list").status_code == 401
    assert (
        _mcp_rpc(client, "tools/list", headers={"X-MCP-Api-Key": "wrong"}).status_code
        == 401
    )
    assert (
        _mcp_rpc(
            client, "tools/list", headers={"Authorization": "Bearer wrong"}
        ).status_code
        == 401
    )

    # Válida con X-MCP-Api-Key y con Bearer
    assert _mcp_rpc(client, "tools/list", headers=mcp_headers).status_code == 200
    assert (
        _mcp_rpc(
            client, "tools/list", headers={"Authorization": f"Bearer {MCP_TEST_KEY}"}
        ).status_code
        == 200
    )


def test_mcp_initialize_and_read_only_tools_list(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    mcp_headers = _enable_mcp_key(monkeypatch)

    init_resp = _mcp_rpc(client, "initialize", headers=mcp_headers)
    assert init_resp.status_code == 200
    init_body = init_resp.json()
    assert init_body["result"]["serverInfo"]["name"] == "smart-surveillance-mcp"

    list_resp = _mcp_rpc(client, "tools/list", headers=mcp_headers)
    assert list_resp.status_code == 200
    tools = list_resp.json()["result"]["tools"]
    names = {tool["name"] for tool in tools}
    assert names == {
        "list_risk_events",
        "get_event_evidence",
        "get_camera_stats",
        "list_cameras",
    }

    # Cualquier tool de escritura o desconocida debe rechazarse
    bad_resp = _mcp_rpc(
        client,
        "tools/call",
        {"name": "delete_event", "arguments": {}},
        headers=mcp_headers,
    )
    assert bad_resp.status_code == 200
    assert "error" in bad_resp.json()


def test_mcp_queries_events_evidence_stats_and_cameras(
    client: TestClient,
    operator_headers: dict[str, str],
    device_headers: dict[str, str],
    valid_jpeg_bytes: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mcp_headers = _enable_mcp_key(monkeypatch)
    now = datetime.now(UTC)
    yesterday = now - timedelta(days=1)

    ev_cam4_confirmed = _create_event_with_frame(
        client, device_headers, valid_jpeg_bytes, camera_channel=4, detected_at=now
    )
    ev_cam4_fp = _create_event_with_frame(
        client, device_headers, valid_jpeg_bytes, camera_channel=4, detected_at=now
    )
    _create_event_with_frame(
        client,
        device_headers,
        valid_jpeg_bytes,
        camera_channel=6,
        detected_at=yesterday,
    )

    # Confirmar uno como amenaza (CRITICAL) y otro como falso positivo
    v1 = client.post(
        f"/api/v1/events/{ev_cam4_confirmed}/verdict",
        headers=operator_headers,
        json={"verdict": "CONFIRMED_THREAT"},
    )
    assert v1.status_code == 201
    v2 = client.post(
        f"/api/v1/events/{ev_cam4_fp}/verdict",
        headers=operator_headers,
        json={"verdict": "FALSE_POSITIVE"},
    )
    assert v2.status_code == 201

    # 1. list_risk_events filtrado por severidad CRITICAL y cámara 4
    events_resp = _mcp_rpc(
        client,
        "tools/call",
        {
            "name": "list_risk_events",
            "arguments": {"severity": "CRITICAL", "camera_id": "4", "limit": 10},
        },
        headers=mcp_headers,
    )
    assert events_resp.status_code == 200
    events_structured = events_resp.json()["result"]["structuredContent"]
    parsed_events = ListRiskEventsOutput.model_validate(events_structured)
    assert parsed_events.total == 1
    assert parsed_events.items[0].id == uuid.UUID(ev_cam4_confirmed)
    assert parsed_events.items[0].detected_at.tzinfo is not None
    assert parsed_events.items[0].frame_urls == [
        f"/api/v1/events/{ev_cam4_confirmed}/frames/1"
    ]

    # 2. get_event_evidence
    ev_resp = _mcp_rpc(
        client,
        "tools/call",
        {"name": "get_event_evidence", "arguments": {"event_id": ev_cam4_confirmed}},
        headers=mcp_headers,
    )
    assert ev_resp.status_code == 200
    ev_parsed = EventEvidenceOutput.model_validate(
        ev_resp.json()["result"]["structuredContent"]
    )
    assert ev_parsed.id == uuid.UUID(ev_cam4_confirmed)
    assert len(ev_parsed.frames) == 1
    assert ev_parsed.frames[0].captured_at.tzinfo is not None

    # 3. get_camera_stats para cámara 4 desde hace 2 horas
    stats_resp = _mcp_rpc(
        client,
        "tools/call",
        {
            "name": "get_camera_stats",
            "arguments": {
                "camera_id": "4",
                "date_from": (now - timedelta(hours=2)).isoformat(),
                "date_to": (now + timedelta(hours=1)).isoformat(),
            },
        },
        headers=mcp_headers,
    )
    assert stats_resp.status_code == 200
    stats_parsed = CameraStatsOutput.model_validate(
        stats_resp.json()["result"]["structuredContent"]
    )
    assert stats_parsed.total_evaluations == 2
    assert stats_parsed.by_hitl_status["CONFIRMED"] == 1
    assert stats_parsed.by_hitl_status["FALSE_POSITIVE"] == 1
    assert stats_parsed.by_hitl_status["PENDING"] == 0
    assert stats_parsed.by_severity["CRITICAL"] == 1
    assert stats_parsed.generated_at.tzinfo is not None

    # 4. list_cameras
    cams_resp = _mcp_rpc(
        client,
        "tools/call",
        {"name": "list_cameras", "arguments": {}},
        headers=mcp_headers,
    )
    assert cams_resp.status_code == 200
    cams_parsed = ListCamerasOutput.model_validate(
        cams_resp.json()["result"]["structuredContent"]
    )
    assert cams_parsed.total >= 1
    assert any(c.channel_number == 4 for c in cams_parsed.cameras)


def test_mcp_rejects_invalid_pydantic_arguments(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    mcp_headers = _enable_mcp_key(monkeypatch)
    resp = _mcp_rpc(
        client,
        "tools/call",
        {
            "name": "list_risk_events",
            "arguments": {"severity": "INVALID_LEVEL", "extra_field": 123},
        },
        headers=mcp_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["error"]["code"] == -32602


def test_mcp_edge_cases_validation_and_disabled(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    mcp_headers = _enable_mcp_key(monkeypatch)

    # camera_id inválido y canal fuera de rango -> -32602
    bad_cam = _mcp_rpc(
        client,
        "tools/call",
        {"name": "get_camera_stats", "arguments": {"camera_id": "not-a-uuid"}},
        headers=mcp_headers,
    )
    assert bad_cam.status_code == 200
    assert bad_cam.json()["error"]["code"] == -32602

    bad_channel = _mcp_rpc(
        client,
        "tools/call",
        {"name": "get_camera_stats", "arguments": {"camera_id": "999"}},
        headers=mcp_headers,
    )
    assert bad_channel.status_code == 200
    assert bad_channel.json()["error"]["code"] == -32602

    # date_from > date_to -> -32602
    now = datetime.now(UTC)
    bad_range = _mcp_rpc(
        client,
        "tools/call",
        {
            "name": "list_risk_events",
            "arguments": {
                "date_from": (now + timedelta(hours=1)).isoformat(),
                "date_to": (now - timedelta(hours=1)).isoformat(),
            },
        },
        headers=mcp_headers,
    )
    assert bad_range.status_code == 200
    assert bad_range.json()["error"]["code"] == -32602

    # Evento inexistente -> isError: True
    missing = _mcp_rpc(
        client,
        "tools/call",
        {"name": "get_event_evidence", "arguments": {"event_id": str(uuid.uuid4())}},
        headers=mcp_headers,
    )
    assert missing.status_code == 200
    assert missing.json()["result"]["isError"] is True

    # MCP_ENABLED=False -> 503
    monkeypatch.setenv("MCP_ENABLED", "false")
    get_settings.cache_clear()
    disabled = _mcp_rpc(client, "tools/list", headers=mcp_headers)
    assert disabled.status_code == 503

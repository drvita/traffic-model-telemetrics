from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from scripts.simulate_edge_events import run_simulation


def test_demo_simulator_smoke_against_central_and_mcp(
    client: TestClient,
    operator_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    mcp_key = "test-mcp-sim-key-123456"
    monkeypatch.setenv("MCP_API_KEY", mcp_key)
    get_settings.cache_clear()

    try:
        results = run_simulation(
            client,
            device_id="dev-mac-webcam-001",
            api_key=settings.SEED_EDGE_API_KEY,
            frames_count=2,
        )
        assert len(results) == 3
        assert {r["risk_tier"] for r in results} == {"LOW", "MEDIUM", "HIGH"}
        assert all(r["event_status"] == "PENDING_REVIEW" for r in results)

        # Visible en API REST usada por central_dashboard
        events_resp = client.get("/api/v1/events", headers=operator_headers)
        assert events_resp.status_code == 200
        assert events_resp.json()["total"] == 3

        # Consultable desde el servidor MCP
        mcp_resp = client.post(
            "/mcp",
            headers={"X-MCP-Api-Key": mcp_key},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_risk_events", "arguments": {"limit": 10}},
            },
        )
        assert mcp_resp.status_code == 200
        structured = mcp_resp.json()["result"]["structuredContent"]
        assert structured["total"] == 3
        assert all(len(item["frame_urls"]) == 2 for item in structured["items"])
    finally:
        monkeypatch.delenv("MCP_API_KEY", raising=False)
        get_settings.cache_clear()

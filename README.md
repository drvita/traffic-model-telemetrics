# Smart Surveillance — Hybrid Edge + Central HITL & MCP Platform

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-0F766E.svg)](LICENSE)

A distributed, intelligent video surveillance platform combining a **hybrid Edge–Central architecture**, real-time **Human-in-the-Loop (HITL)** operator verification, and a **read-only MCP Server** for agentic querying.

## Why It Matters

Streaming raw 24/7 video to the cloud wastes bandwidth, increases storage cost, and floods operators with false-positive motion alerts. By filtering locally at the **Edge** (MOG2 motion + **YOLO11n** person confirmation) and sending only verified HD bursts to a **Central** FastAPI/Redis/`pgvector`/ONNX plane, teams dramatically reduce noise and bandwidth while enabling fast operator review and structured AI querying via MCP.

## Documentation

- **Architecture, C4 Diagrams & Sequence Flows:** [ARCHITECTURE.md](./ARCHITECTURE.md)
- **Changelog:** [CHANGELOG.md](./CHANGELOG.md)
- **License:** [Apache 2.0](./LICENSE) (commercial use permitted)

---

## Two-Plane Architecture

1. **Edge Plane (`edge_client/` — Raspberry Pi 5 or always-on PC)**
   - Monitors RTSP cameras (or local webcam in development), applies MOG2 motion filtering + **YOLO11n** person confirmation, and transmits only relevant bursts using an offline-resilient SQLite WAL buffer.
   - Deployed independently via `docker-compose.edge.yml`.
2. **Central / Cloud Plane (`docker-compose.yml`)**
   - **`central_server/`** (FastAPI, SQLAlchemy Async, Alembic, Redis, PostgreSQL 15 + `pgvector`, ONNX Runtime): idempotent ingestion, evaluation queues, WebSockets, and **read-only MCP Server** (`POST /mcp`).
   - **`central_dashboard/`** (Next.js 16, React 19, TypeScript, Tailwind CSS): dark-mode SOC PWA console (`#0B0F14`, `#131A22`, `#1F2937`, `#06B6D4`, `IBM Plex Sans / Mono`, flat zero-gradient design) for real-time HITL validation.

---

## Quickstart — Central Plane + Synthetic Simulator (No Camera Required)

```bash
cp .env.example .env
# Set JWT_SECRET_KEY and MCP_API_KEY in .env

docker compose -f docker-compose.yml up -d --build
```

Default endpoints:
- **Central API:** `http://localhost:8000` (`GET /api/health`)
- **Central Dashboard:** `http://localhost:3000`
- **Read-Only MCP Server:** `http://localhost:8000/mcp`

Inject synthetic event bursts (`LOW`, `MEDIUM`, `HIGH`) without physical RTSP hardware:

```bash
cd central_server
python scripts/simulate_edge_events.py \
  --base-url http://localhost:8000 \
  --device-id dev-mac-webcam-001 \
  --api-key dev-edge-api-key \
  --frames 3
```

---

## Independent Edge Deployment (Raspberry Pi 5 / Local PC)

On the edge machine connected to RTSP cameras:

```bash
cp edge_client/.env.example edge_client/.env
# Configure CENTRAL_API_URL, EDGE_DEVICE_ID, EDGE_API_KEY, and RTSP_*

docker compose -f docker-compose.edge.yml up -d --build
```

`docker-compose.edge.yml` runs completely independently from `postgres`, `redis`, and `central_server`.

---

## Connecting to the Read-Only MCP Server

The MCP server is mounted at `POST /mcp` (Streamable HTTP JSON-RPC 2.0) and requires `X-MCP-Api-Key` or `Authorization: Bearer <MCP_API_KEY>` (fail-closed when `MCP_API_KEY` is empty).

Available tools (strict Pydantic validation, ISO 8601 UTC timestamps, read-only):
- `list_risk_events(severity, camera_id, date_from, date_to, status, limit)`
- `get_event_evidence(event_id)`
- `get_camera_stats(camera_id, date_from, date_to)`
- `list_cameras()`

Example request with `curl`:

```bash
curl -s http://localhost:8000/mcp \
  -H "Content-Type: application/json" \
  -H "X-MCP-Api-Key: $MCP_API_KEY" \
  -d '{
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {
      "name": "get_camera_stats",
      "arguments": {"camera_id": "4"}
    }
  }'
```

---

## Fitness Functions & Local Validation

- **`central_server/`:** `ruff check . && lint-imports && pytest -q`
- **`edge_client/`:** `python3 -m compileall -q src tests && pytest -q`
- **`central_dashboard/`:** `npm run lint && npx tsc --noEmit && npm run build`

---

## License

Licensed under the [Apache License 2.0](./LICENSE).

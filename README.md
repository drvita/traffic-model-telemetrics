# Smart Surveillance (Edge + Central HITL + MCP)

Sistema distribuido de videovigilancia inteligente con **arquitectura híbrida Edge–Central**, revisión **Human-in-the-Loop (HITL)** en tiempo real y **servidor MCP** de solo lectura para consultas agénticas.

- **Licencia:** [Apache 2.0](./LICENSE) (uso comercial permitido)
- **Arquitectura detallada y diagramas C4 / secuencia:** [ARCHITECTURE.md](./ARCHITECTURE.md)
- **Historial de cambios:** [CHANGELOG.md](./CHANGELOG.md)

---

## Arquitectura en 2 Planos

1. **Plano Local / Edge (`edge_client/` — Raspberry Pi 5 o PC sin hibernar)**
   - Inspecciona cámaras RTSP (o webcam local en desarrollo), aplica filtro de movimiento MOG2 + confirmación de persona con YOLO11n y envía únicamente ráfagas relevantes con buffer offline SQLite WAL.
   - Se despliega de forma independiente con `docker-compose.edge.yml`.
2. **Plano Central / Nube (`docker-compose.yml`)**
   - **`central_server/`** (FastAPI, SQLAlchemy Async, Alembic, Redis, PostgreSQL 15 + `pgvector`, ONNX Runtime): ingesta idempotente, colas de evaluación, WebSockets y servidor **MCP** (`POST /mcp`).
   - **`central_dashboard/`** (Next.js 16, React 19, TypeScript, Tailwind CSS): consola PWA SOC oscura (`#0B0F14`, `#131A22`, `#1F2937`, `#06B6D4`, `IBM Plex Sans / Mono`, sin degradados) para validación HITL.

---

## Quickstart — Plano Central + Simulador Demo (sin cámara física)

```bash
cp .env.example .env
# Configura JWT_SECRET_KEY y MCP_API_KEY en .env

docker compose -f docker-compose.yml up -d --build
```

Servicios estándar:
- **Central API:** `http://localhost:8000` (`GET /api/health`)
- **Central Dashboard:** `http://localhost:3000`
- **MCP Server (solo lectura):** `http://localhost:8000/mcp`

Inyecta ráfagas sintéticas (`LOW`, `MEDIUM`, `HIGH`) sin necesidad de hardware RTSP:

```bash
cd central_server
python scripts/simulate_edge_events.py \
  --base-url http://localhost:8000 \
  --device-id dev-mac-webcam-001 \
  --api-key dev-edge-api-key \
  --frames 3
```

---

## Despliegue Separado del Plano Edge (Raspberry Pi 5 / PC Local)

En la máquina local conectada a las cámaras RTSP:

```bash
cp edge_client/.env.example edge_client/.env
# Configura CENTRAL_API_URL, EDGE_DEVICE_ID, EDGE_API_KEY y RTSP_*

docker compose -f docker-compose.edge.yml up -d --build
```

`docker-compose.edge.yml` es completamente independiente de `postgres`, `redis` y `central_server`.

---

## Conexión a Servidor MCP (Solo Lectura)

El servidor MCP se monta en `POST /mcp` (Streamable HTTP JSON-RPC 2.0) y exige cabecera `X-MCP-Api-Key` o `Authorization: Bearer <MCP_API_KEY>` (fail-closed si `MCP_API_KEY` está vacía).

Tools disponibles (solo lectura, validación Pydantic estricta, timestamps ISO 8601 UTC):
- `list_risk_events(severity, camera_id, date_from, date_to, status, limit)`
- `get_event_evidence(event_id)`
- `get_camera_stats(camera_id, date_from, date_to)`
- `list_cameras()`

Ejemplo de consulta con `curl`:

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

## Fitness Functions y Validación Local

- **`central_server/`:** `ruff check . && lint-imports && pytest -q`
- **`edge_client/`:** `python3 -m compileall -q src tests && pytest -q`
- **`central_dashboard/`:** `npm run lint && npx tsc --noEmit && npm run build`

> Nota: `preview_edge_suggestions.py` se conserva en la raíz porque es importado por `edge_client/tests/test_preview_script.py`.

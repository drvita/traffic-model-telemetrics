# Central Server (`central_server`) — Backend FastAPI + Workers IA

Servidor central encargado de recibir los eventos y ráfagas de imágenes de múltiples nodos `edge_client`, persistir metadatos y vectores faciales en **PostgreSQL 15 (`pgvector`)**, orquestar colas de procesamiento en **Redis 7.2**, notificar en tiempo real a los operadores mediante **WebSockets** hacia `central_dashboard` (PWA), y ejecutar el pipeline biométrico ONNX (`det_500m.onnx`, `2.7_80x80_MiniFASNetV2.onnx`, `w600k_mbf.onnx`) y de análisis de amenazas en la Fase 2.

## Documentación

- [docs/PLAN.md](docs/PLAN.md) — Plan de implementación (Fase 1 y Fase 2).
- [docs/RESPONSABILIDADES.md](docs/RESPONSABILIDADES.md) — Contratos API, colas Redis, WebSockets y SLAs.

## Endpoints Base Previstos

- `GET /api/health` — Salud de API, PostgreSQL (`pgvector`) y Redis.
- `POST /api/v1/auth/login` — Autenticación JWT para operadores.
- `POST /api/v1/events` — Registro de evento humano desde `edge_client`.
- `POST /api/v1/events/{event_id}/frames` — Ingesta progresiva de frames (1..15).
- `POST /api/v1/events/{event_id}/verdict` — Clasificación HITL del operador humano.
- `WS /ws/operator` — Canal en tiempo real hacia `central_dashboard`.

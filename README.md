# Rec-Cam — Plataforma de Videovigilancia Inteligente Híbrida (Edge + Central HITL)

Monorepo preparado para el desarrollo escalonado de un sistema comercial de monitoreo multi-cliente en dos fases:
- **Fase 1 (50% Agente / 50% Humano - HITL):** La Raspberry Pi 5 en casa del cliente filtra movimiento con OpenCV y valida presencia humana localmente con **YOLO11n**, enviando ráfagas HD (1 FPS x 15s) al servidor central para que un operador valide desde la consola PWA y pueda conectarse en vivo.
- **Fase 2 (Asistencia Biométrica e Intenciones):** El servidor central procesa las ráfagas en colas Redis (2 a 8 workers) con modelos ONNX (`det_500m.onnx`, `2.7_80x80_MiniFASNetV2.onnx`, `w600k_mbf.onnx`) + `pgvector`, silenciando rostros de confianza, almacenando desconocidos para búsqueda entre cámaras y alertando ante evasión de rostro (15s) o indicios de amenaza.

## Estructura del Monorepo

| Servicio / Carpeta | Tecnología | Puerto | Documentación |
| :--- | :--- | :--- | :--- |
| `edge_client/` | Python, OpenCV, YOLO11n (ARM64 / RPi 5) | — | [PLAN](edge_client/docs/PLAN.md) · [RESPONSABILIDADES](edge_client/docs/RESPONSABILIDADES.md) |
| `central_server/` | FastAPI, SQLAlchemy Async, ONNX Runtime | `8000` | [PLAN](central_server/docs/PLAN.md) · [RESPONSABILIDADES](central_server/docs/RESPONSABILIDADES.md) |
| `central_dashboard/` | Next.js 16 PWA (UI obligatoria vía **Stitch MCP**) | `3000` | [PLAN](central_dashboard/docs/PLAN.md) · [RESPONSABILIDADES](central_dashboard/docs/RESPONSABILIDADES.md) |
| `postgres` | `pgvector/pgvector:pg15` | `5432` | [init.sql](infra/postgres/init.sql) |
| `redis` | `redis:7.2-alpine` | `6379` | — |

## Arranque de Infraestructura Base

```bash
cp .env.example .env
cp edge_client/.env.example edge_client/.env   # o mantener tus credenciales Dahua existentes
docker compose up -d postgres redis
# Para levantar toda la pila preparada:
docker compose up --build -d
```

## Desarrollo con Agentes (Software Factory Harness)

Este repositorio implementa el protocolo de **Fábrica de Desarrollo Agéntica**:
- Punto de entrada para agentes: [AGENTS.md](AGENTS.md)
- Reglas de operación y triage: [.agents/rules/harness-protocol.md](.agents/rules/harness-protocol.md)
- Grafo de memoria operativa (ignorado en git): `02-docs/INDEX.md`

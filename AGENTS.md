# AGENTS.md — Guía Maestra del Repositorio (`rec-cam`)

## Trato y Principios
- Dirígete siempre al usuario como **Ingeniero**.
- Apégate estrictamente a las buenas prácticas de ingeniería (código modular, sin duplicación, validación de entradas, aislamiento multi-tenant y pruebas reales).

## Arquitectura del Sistema (Monorepo en 2 Fases)
- **`edge_client/`** (Raspberry Pi 5 / ARM64): Lee sub-streams RTSP Dahua (`subtype=1`), filtra movimiento (OpenCV MOG2 / CGI), confirma humanos localmente con **YOLO11n**, y envía ráfagas HD (`subtype=0`, 1 FPS x 15s) al servidor central.
- **`central_server/`** (FastAPI, puerto `8000`): Ingesta de eventos, autenticación JWT + API Key, colas en **Redis 7.2** (2..8 workers), persistencia + búsqueda vectorial en **PostgreSQL 15 (`pgvector`)** y **WebSockets** hacia operadores. En Fase 2 corre `det_500m.onnx`, `2.7_80x80_MiniFASNetV2.onnx` y `w600k_mbf.onnx`.
- **`central_dashboard/`** (Next.js 16 PWA, puerto `3000`): Consola liviana para empleados (HITL 50% agente / 50% humano en Fase 1; asistencia biométrica y búsqueda cross-cámara en Fase 2).
- **Infraestructura (`docker-compose.yml`):** `pgvector/pgvector:pg15` (`5432`) y `redis:7.2-alpine` (`6379`).

## Regla Mandatoria de UI/UX (`stitch` MCP)
> **OBLIGATORIO:** Toda pantalla, componente o ajuste visual en `central_dashboard` **DEBE** diseñarse y validarse primero mediante el servidor MCP **`stitch`** antes de escribir código Next.js (ver `.agents/skills/stitch-ui-workflow/SKILL.md`), y verificarse al finalizar con el subagente `browser` en Desktop y Móvil/Tablet.

## Memoria Operativa y Protocolo de Fábrica
1. Lee primero **[`02-docs/INDEX.md`](02-docs/INDEX.md)** (ignorado en git) y abre únicamente los nodos relevantes para tu tarea.
2. Sigue el protocolo de triage y ciclo gobernado en **[`.agents/rules/harness-protocol.md`](.agents/rules/harness-protocol.md)**.
3. Revisa `docs/PLAN.md` y `docs/RESPONSABILIDADES.md` dentro del servicio donde trabajes.

## Skills Disponibles (`.agents/skills/`)
- `architecture-reviewer` — Orquestador Triage → Spec → Builder → Revisores (`research` + `stitch`/`browser`) → Evaluador (máx. 3 intentos).
- `stitch-ui-workflow` — Flujo obligatorio con **Stitch MCP** para diseñar/editar/validar UI de `central_dashboard`.
- `edge-vision-pipeline` — Buenas prácticas RTSP Dahua, MOG2, YOLO11n y ráfaga 15s en `edge_client`.
- `hitl-central-backend` — FastAPI, Redis, WebSockets y pipeline ONNX + `pgvector` en `central_server`.

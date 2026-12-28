# AGENTS.md — Guía Maestra del Repositorio (`smart-surveillance`)

## Trato y Principios
- Dirígete siempre al usuario como **Ingeniero**.
- Apégate estrictamente a las buenas prácticas de ingeniería (código modular, sin duplicación, validación de entradas, aislamiento multi-tenant y pruebas reales).

## Fuente de Verdad Arquitectónica
- Arquitectura global Edge–Central + Event-Driven + MCP: **[`ARCHITECTURE.md`](ARCHITECTURE.md)**.

## Arquitectura del Sistema (Despliegue Separado)
- **`edge_client/`** (Plano Local — Raspberry Pi 5 / PC sin hibernar): Lee cámaras RTSP configuradas, filtra movimiento (OpenCV MOG2 / CGI), confirma humanos localmente con **YOLO11n**, y envía reportes/ráfagas HD (`subtype=0`, 1 FPS x 15s) al servidor central por HTTPS + API Key.
- **`central_server/`** (Plano Central / Nube — FastAPI, puerto `8000`): Ingesta de eventos, autenticación JWT + API Key, evaluación/etiquetado de riesgos con colas **Redis 7.2** (2..8 workers), persistencia + búsqueda vectorial en **PostgreSQL 15 (`pgvector`)**, **WebSockets** hacia operadores y **Servidor MCP** de solo lectura para consultas agénticas.
- **`central_dashboard/`** (Plano Central / Nube — Next.js 16 PWA, puerto `3000`): Consola liviana HITL para segunda evaluación humana (relevante vs. falso positivo).
- **Infraestructura (`docker-compose.yml`):** `pgvector/pgvector:pg15` (`5432`) y `redis:7.2-alpine` (`6379`).

## Regla Mandatoria de UI/UX (`stitch` MCP)
> **OBLIGATORIO:** Toda pantalla, componente o ajuste visual en `central_dashboard` **DEBE** diseñarse y validarse primero mediante el servidor MCP **`stitch`** antes de escribir código Next.js (ver `.agents/skills/stitch-ui-workflow/SKILL.md`), y verificarse al finalizar con el subagente `browser` en Desktop y Móvil/Tablet.

## Memoria Operativa y Protocolo de Fábrica
1. Lee primero **[`ARCHITECTURE.md`](ARCHITECTURE.md)** y después **[`02-docs/INDEX.md`](02-docs/INDEX.md)** (ignorado en git), abriendo únicamente los nodos relevantes.
2. Sigue el protocolo de triage, ciclo gobernado y **Conventional Commit atómico por SPEC aprobado** en **[`.agents/rules/harness-protocol.md`](.agents/rules/harness-protocol.md)**.
3. Revisa `docs/PLAN.md` y `docs/RESPONSABILIDADES.md` dentro del servicio donde trabajes.

## Skills Disponibles (`.agents/skills/`)
- `architecture-reviewer` — Orquestador Triage → Spec → Builder → Revisores (`research` + `stitch`/`browser`) → Evaluador (máx. 3 intentos) → Commit atómico al aprobar.
- `stitch-ui-workflow` — Flujo obligatorio con **Stitch MCP** para diseñar/editar/validar UI de `central_dashboard`.
- `edge-vision-pipeline` — Buenas prácticas RTSP, MOG2, YOLO11n y ráfagas en `edge_client`.
- `hitl-central-backend` — FastAPI, Redis, WebSockets, pipeline ONNX + `pgvector` y MCP en `central_server`.

---
name: architecture-reviewer
description: >-
  Orquesta el ciclo Spec-Driven completo de la fábrica de desarrollo en rec-cam:
  Triage -> Spec -> Builder -> Revisores Independientes (research + Stitch/browser) -> Evaluador (máx. 3 intentos).
  Activar obligatoriamente en tareas complejas, cambios multi-servicio, migraciones pgvector,
  seguridad/auth, pipelines ONNX o nuevas vistas en central_dashboard.
---

# Architecture Reviewer — Orquestador del Ciclo Gobernado (`rec-cam`)

## Paso 0: Lectura Selectiva y Triage
1. Lee `ARCHITECTURE.md`, `02-docs/INDEX.md` y abre solo los nodos relevantes (`edge-client.md`, `central-server.md`, `central-dashboard.md`, `eventos-y-websockets.md`).
2. Verifica el `PLAN.md` y `RESPONSABILIDADES.md` del servicio correspondiente para asegurar que la tarea respeta la fase actual (Fase 1 HITL vs Fase 2 Biométrica).
3. Confirma que la tarea clasifica como **Compleja** y asigna el siguiente identificador `SPEC-XXX-slug`.

## Paso 1: Creación de la Especificación
1. Crea `02-docs/specs/SPEC-XXX-slug/` copiando las plantillas de `02-docs/specs/_TEMPLATE/`.
2. Completa `spec.md` con:
   - Requerimiento, fase y servicios afectados.
   - Contratos REST, colas Redis, mensajes WebSocket o tablas `pgvector` afectados.
   - Si afecta UI (`central_dashboard`): referencia de proyecto/pantallas en **Stitch MCP** (activando `stitch-ui-workflow`).
   - Criterios de aceptación verificables y regresiones a evitar.

## Paso 2: Builder + Comandos Reales de Verificación
Implementa la solución cumpliendo los estándares de calidad del repositorio y ejecuta las validaciones reales del servicio:

- **`edge_client/`**
  ```bash
  cd edge_client
  python3 -m py_compile src/**/*.py 2>/dev/null || python3 -m compileall -q src
  pytest -q   # si existen pruebas
  ```
- **`central_server/`**
  ```bash
  cd central_server
  ruff check .
  pytest -q
  curl -sf http://localhost:8000/api/health
  ```
- **`central_dashboard/`**
  ```bash
  cd central_dashboard
  npm run lint
  npx tsc --noEmit
  npm run build
  ```

## Paso 3: Revisores Independientes
1. **Revisión de Seguridad y Arquitectura (`research`):**
   - Lanza el subagente `research` (solo lectura) para auditar aislamiento multi-tenant (`client_id`, listas de rostros `TRUSTED`), validación de entradas, secretos, modularidad y migraciones `pgvector`.
   - Registra el dictamen en `02-docs/specs/SPEC-XXX-slug/review-seguridad.md`.
2. **Revisión UX/UI (`stitch` + `browser`) — Obligatoria si toca `central_dashboard`:**
   - Verifica que los diseños existan y hayan sido aprobados en **Stitch MCP**.
   - Lanza el subagente `browser` contra `http://localhost:3000` probando flujos reales en **Desktop** (ej. 1440x900) y **Tablet/Móvil** (ej. 390x844), consola sin errores y estados de carga/error/WebSocket.
   - Registra el dictamen en `02-docs/specs/SPEC-XXX-slug/review-ux-ui.md`.

## Paso 4: Evaluador (Máximo 3 Intentos)
1. Contrasta toda la evidencia real (tests, curl `/api/health`, `review-seguridad.md`, `review-ux-ui.md`) contra `spec.md` y documenta en `evaluacion.md`.
2. Si falta un criterio: cambia a `DEVUELTO_A_BUILDER`, corrige y re-valida (incrementando `Intento actual: N / 3`, sin commit).
3. Si falla en el **3.º intento**: marca `REQUIERE_INTERVENCION_HUMANA`, detén el ciclo e informa al Ingeniero con el diagnóstico exacto (sin commit).
4. Si aprueba (`APROBADO`) sin errores:
   - Verifica `git status --short` para asegurar que `02-docs/`, `.env*`, `*.pt`, `*.onnx`, `central_server/storage/` y `edge_client/data/` no están en staging.
   - Crea un **Conventional Commit** atómico solo con los archivos del SPEC (`git commit -m "<tipo>(<servicio>): <resumen> (SPEC-XXX)"`).
   - Registra el hash del commit en `evaluacion.md`, marca `spec.md` como `APROBADO` y actualiza `02-docs/servicios/`, `02-docs/contratos/` y `02-docs/INDEX.md`.

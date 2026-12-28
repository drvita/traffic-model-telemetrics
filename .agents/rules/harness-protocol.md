# Protocolo del Harness de Fábrica de Desarrollo (`rec-cam`)

## 1. Lectura de Arquitectura y Navegación Económica de Memoria (`02-docs/`)
- Antes de planear o editar código, lee **[`ARCHITECTURE.md`](../../ARCHITECTURE.md)** y después **`02-docs/INDEX.md`**.
- Abre **únicamente** los nodos de `02-docs/servicios/` y `02-docs/contratos/` relacionados con la tarea actual.
- Consulta también `PLAN.md` y `RESPONSABILIDADES.md` dentro de la carpeta `docs/` del servicio afectado (`edge_client/docs/`, `central_server/docs/`, `central_dashboard/docs/`).

## 2. Regla Mandatoria de Diseño UI/UX (`stitch` MCP)
- **Todo desarrollo o modificación visual en `central_dashboard` (Next.js 16 PWA) DEBE pasar primero por el servidor MCP `stitch`.**
- Prohibido implementar nuevas pantallas o componentes de interfaz directamente en código sin haber generado/editado y validado el diseño en Stitch MCP siguiendo `.agents/skills/stitch-ui-workflow/SKILL.md`.
- Toda entrega con cambios en `central_dashboard` requiere además validación visual real en Desktop y Tablet/Móvil usando el subagente `browser`.

## 3. Triage Inicial
Evalúa la complejidad antes de ejecutar:
- **Tarea Sencilla:** 1–2 archivos locales, sin cambios de esquema en `pgvector`, sin cambios de contratos REST/WebSocket/Redis, sin autenticación/seguridad y sin flujos UI nuevos.
  - Acción: Ejecución directa + comandos de validación técnica del servicio afectado.
- **Tarea Compleja:** Múltiples archivos o servicios, migraciones SQL/vectoriales, cambios en contratos entre `edge_client` / `central_server` / `central_dashboard`, reglas de seguridad/auth, pipelines ONNX o pantallas/flujos UI nuevos.
  - Acción: Activar obligatoriamente la skill **`architecture-reviewer`** y seguir el ciclo completo.

## 4. Ciclo Gobernado para Tareas Complejas
```text
Triage -> Spec (02-docs/specs/SPEC-XXX-slug/spec.md)
       -> Builder (implementación + validaciones reales)
       -> Revisores Independientes:
            - Subagente `research` -> review-seguridad.md
            - Stitch MCP + Subagente `browser` (si toca UI) -> review-ux-ui.md
       -> Evaluador (evaluacion.md, máximo 3 intentos)
```
- Si el Evaluador rechaza en el **3.º intento**, detener de inmediato y escalar al Ingeniero con el diagnóstico exacto (sin commit).
- Cuando el Evaluador aprueba (`APROBADO`) sin errores: verificar `git status --short` (excluyendo `02-docs/`, `.env*`, `*.pt`, `*.onnx`, `central_server/storage/`, `edge_client/data/`), crear un **Conventional Commit** atómico solo con los archivos del SPEC, registrar el hash en `evaluacion.md`, actualizar el nodo afectado en `02-docs/servicios/` y cerrar el `spec.md`.

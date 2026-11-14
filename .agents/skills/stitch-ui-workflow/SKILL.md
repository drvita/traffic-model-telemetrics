---
name: stitch-ui-workflow
description: >-
  Flujo obligatorio con el servidor MCP de Stitch para diseñar, generar, editar y validar
  todas las interfaces y experiencia de usuario de central_dashboard (Next.js 16 PWA)
  antes de escribir código React/Next.js.
---

# Stitch UI Workflow (Mandatorio para `central_dashboard`)

> [!IMPORTANT]
> En `rec-cam`, **ninguna pantalla o componente de `central_dashboard` se diseña desde cero en código**. Todo cambio visual se construye y valida primero usando las herramientas del servidor MCP **`stitch`** (`call_mcp_tool` con `ServerName: "stitch"`).

## Paso 1: Verificar o Crear el Proyecto en Stitch
1. Revisa `central_dashboard/docs/stitch/` (si ya existe un `projectId` documentado) o lista los proyectos existentes:
   - `call_mcp_tool(ServerName="stitch", ToolName="list_projects", Arguments={})`
2. Si aún no existe el proyecto del Centro de Monitoreo (`Rec-Cam HITL Console`), créalo:
   - `call_mcp_tool(ServerName="stitch", ToolName="create_project", Arguments={"title": "Rec-Cam Central Monitor PWA"})`
3. Guarda el `projectId` (sin el prefijo `projects/`) en `central_dashboard/docs/stitch/README.md` para futuros agentes.

## Paso 2: Design System Operativo 24/7
Antes de generar múltiples pantallas, asegura un Design System consistente orientado a centros de vigilancia:
1. Consulta si ya hay design systems: `list_design_systems`.
2. Si no existe, crea uno con `create_design_system` y aplícalo inmediatamente con `update_design_system`:
   - `colorMode`: `"DARK"` (reduce fatiga visual en turnos nocturnos de monitoreo).
   - Tipografía legible para tablas y timestamps (`INTER` o `IBM_PLEX_SANS` + mono para IDs).
   - Paleta semántica clara:
     - Crítico / Intruso confirmado: rojo alto contraste.
     - Alerta / 15s sin rostro / Desconocido: ámbar.
     - Tránsito / Baja prioridad: azul/slate.
     - Persona de confianza: verde esmeralda discreto.

## Paso 3: Generar y Refinar Pantallas
1. Para una pantalla nueva usa `generate_screen_from_text` indicando:
   - `projectId`
   - `deviceType`: `"DESKTOP"` para la estación del monitorista o `"MOBILE"` / `"TABLET"` para la versión PWA móvil.
   - `designSystem`: el ID de asset obtenido en el Paso 2.
   - `prompt`: descripción funcional exacta (ej. cola de eventos a la izquierda, carrusel de 15 frames llegando en vivo al centro, botón "Conectar Cámara en Tiempo Real" y botonera rápida HITL `[1..4]` a la derecha).
2. Si una generación falla por timeout, **no reintentes inmediatamente**: consulta el estado con `get_screen` (`projects/{project}/screens/{screen}`).
3. Para iterar sobre feedback o mejorar UX sin rehacer desde cero, usa `edit_screens` (`selectedScreenIds`) o `generate_variants`.

## Paso 4: Descargar Referencias y Pasar a Código Next.js 16
1. Obtén detalles y URLs de recursos con `get_screen` y descarga activos/referencias con `download_file` hacia `central_dashboard/docs/stitch/` (o referencia los IDs).
2. Implementa en `central_dashboard/src/` respetando fielmente la jerarquía visual, espaciado y flujos validados en Stitch.
3. Si el resultado implementado requiere ajustes de usabilidad, actualiza primero el diseño en Stitch y luego sincroniza el código.
4. Valida finalmente la aplicación viva con el subagente `browser` en Desktop y Móvil/Tablet.

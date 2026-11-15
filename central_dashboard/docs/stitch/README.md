# Referencias de Diseño Stitch MCP — `central_dashboard`

- **Proyecto Stitch:** `Rec-Cam Central Monitor PWA`
- **Project ID:** `14037724975698799073`
- **Design System Asset ID:** `assets/9956404202863700606` (`Rec-Cam Tactical Dark 24/7`)

## Tokens del Design System
- **Modo:** `DARK` (optimizado para turnos 24/7)
- **Tipografías:** `Space Grotesk` (títulos/UI), `Inter` (cuerpo), `JetBrains Mono` (timestamps, IDs de dispositivo, códigos y atajos de teclado)
- **Colores Semánticos:**
  - Fondo operativo base: `#090d16` / `#0f131c`
  - Superficies/tarjetas: `#111827` / `#181b25` / `#1c1f29`
  - Crítico / Amenaza Confirmada: `#ef4444`
  - Alerta / Alta / Pendiente: `#f59e0b`
  - Tránsito / Baja Prioridad: `#38bdf8`
  - Persona de Confianza / Dispositivo Online / WS Live: `#10b981`

## Pantallas Generadas y Validadas en Stitch

| Ruta / Vista | Dispositivo | Screen ID | Archivo HTML Stitch | Screenshot Stitch |
| :--- | :--- | :--- | :--- | :--- |
| Consola Principal HITL (`/monitor`) | `DESKTOP` | `e8a6676bfc8042298ec0cd85ae9b354f` | `projects/14037724975698799073/files/77b6d2b3d7e64b8e813aaed83eb00f37` | `projects/14037724975698799073/files/f366937dbf02444d8e5d68f1ab58ad6c` |
| Gestión de Clientes y Edge (`/clients`) | `DESKTOP` | `32d07ac0caa14b9d87418be50481e93c` | `projects/14037724975698799073/files/df0fdd0c852a48b893dc3f83a888082a` | `projects/14037724975698799073/files/2abc375920c14e6896fb93d71162cd8a` |
| Login de Operador (`/login`) | `DESKTOP` | `90177167420b40f78d23cf8520e0966b` | `projects/14037724975698799073/files/7a2ae6bdabbe4297809b27396ab67a1b` | `projects/14037724975698799073/files/c5c8e2a6a7dd412593e5f010fea80c9f` |
| Métricas Comerciales (`/analytics`) | `DESKTOP` | `db30c390dd2a4e9584b18c0c38c1016d` | `projects/14037724975698799073/files/2fc6d041e2fc4532a32a93c919754054` | `projects/14037724975698799073/files/929644f1693241bfacfea5a53744fdc6` |
| Consola Móvil/Tablet PWA (`/monitor`) | `MOBILE` | `9da937eed68943d2b729e3dc2e5387f6` | `projects/14037724975698799073/files/5fe32a29b25a4ef99616c51424164414` | `projects/14037724975698799073/files/c45536264f1f4791b5af05fd8e966f3c` |

## Actualización SPEC-005 (2026-11-14)
- **Pantalla editada en Stitch (`edit_screens`):** `e8a6676bfc8042298ec0cd85ae9b354f` (`Consola Principal HITL 24/7 - Rec-Cam`, evento `f4a23018`).
- **Ajustes validados:**
  1. Filtros laterales reemplazados por 3 opciones exactas: `Pendientes`, `Amenazas` y `Todos`.
  2. Estado vacío de felicitación cuando `Pendientes == 0`: tarjeta táctica central con ícono `check_circle` verde esmeralda y título **`¡Felicidades! No tienes nada más por revisar`**, más botones secundarios hacia `Amenazas` y `Todos`.

## Actualización SPEC-006 (2026-11-15)
- **Pantalla editada en Stitch (`edit_screens` desde `e8a6676bfc8042298ec0cd85ae9b354f`):** **`006c6b34b678445cbc2b3f6a1ae1487f`** (`Consola Principal HITL 24/7 (SPEC-006 Series en Curso) - Rec-Cam`).
- **Archivos Stitch:**
  - HTML: `projects/14037724975698799073/files/fe2bb60966d147bcb259ca3971b3f926`
  - Screenshot: `projects/14037724975698799073/files/4dd0ef8449c9438c8c9d4f0323a4e087`
- **Ajustes validados:**
  1. Distinción explícita entre **`EN CURSO • Recibiendo`** (ámbar/pulso cuando la ráfaga sigue abierta esperando presencia o confirmación de salida) y **`SERIE COMPLETA`** (esmeralda cuando `is_final=true` y `closed_at` está definido).
  2. Tira de frames dinámica para series mayores a 15 frames (`24/30+` frames hasta 120) con marcadores explícitos de primer frame (`INI`) y cierre (`FIN`), sin desbordar la grilla ni el visor principal.
  3. Banner consultivo **"Estado de la Serie"** en `VerdictControls` para ayudar al operador a decidir si espera el cierre o emite veredicto anticipado.

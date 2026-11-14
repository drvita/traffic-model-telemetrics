# Plan de Implementación — `central_dashboard` (Next.js 16 PWA)

## 1. Visión del Servicio

`central_dashboard` es la estación de trabajo de los empleados/monitoristas. Al construirse como una **PWA (Progressive Web App)** con **Next.js 16**, toda la carga de renderizado, reproducción de alertas sonoras, notificaciones de escritorio y caché offline recae en la máquina de cada operador, permitiendo que el `central_server` atienda a decenas o cientos de residencias simultáneamente sin sobrecarga de UI.

> [!IMPORTANT]
> **Uso Mandatorio de Stitch MCP (`stitch`):**
> Ningún componente o vista de `central_dashboard` debe programarse "a ciegas". Todo flujo UI nuevo o rediseño debe generarse, iterarse y validarse primero en **Stitch MCP** (`create_design_system`, `generate_screen_from_text`, `edit_screens`, `get_screen`) y exportarse/contrastarse contra los criterios de experiencia de usuario del centro de monitoreo antes de pasar a React/Next.js.

---

## 2. Arquitectura Objetivo

```text
central_dashboard/
├── docs/
│   ├── PLAN.md
│   ├── RESPONSABILIDADES.md
│   └── stitch/                    # Referencias visuales, IDs de proyecto/pantallas Stitch y design.md
├── public/
│   ├── manifest.webmanifest       # Configuración instalable PWA
│   ├── sw.js                      # Service Worker (notificaciones y caché de shell)
│   └── sounds/                    # Alertas sonoras diferenciadas (prioridad alta vs media)
├── src/
│   ├── app/
│   │   ├── layout.tsx             # Shell oscuro optimizado para centros de monitoreo 24/7
│   │   ├── login/page.tsx         # Login de empleado / monitorista
│   │   ├── monitor/page.tsx       # Consola principal en tiempo real (WebSocket + cola + visor)
│   │   ├── clients/page.tsx       # Directorio de clientes y cámaras activas
│   │   ├── faces/page.tsx         # (Fase 2) Personas de confianza vs Intrusos y búsqueda cross-cámara
│   │   └── analytics/page.tsx     # Métricas de precisión comercial (Falsos positivos vs Confirmados)
│   ├── components/
│   │   ├── EventQueue.tsx         # Lista priorizada en vivo de eventos entrantes
│   │   ├── BurstViewer.tsx        # Carrusel/reproductor en vivo de ráfaga 1..15 frames
│   │   ├── LiveCameraModal.tsx    # Conexión en tiempo real (WebRTC/HLS/MJPEG) bajo demanda
│   │   └── VerdictControls.tsx    # Botonera rápida HITL con atajos de teclado (1, 2, 3, 4)
│   ├── hooks/
│   │   ├── useOperatorSocket.ts   # Conexión persistente WS /ws/operator con reconexión automática
│   │   └── useAlertAudio.ts       # Notificaciones sonoras y Web Notifications API
│   └── lib/
│       └── api.ts                 # Cliente tipado hacia central_server (REST + JWT)
├── Dockerfile
└── package.json
```

---

## 3. Plan por Fases

### Fase 0: Diseño Obligatorio en Stitch MCP
Antes de generar el código Next.js:
1. Crear o recuperar proyecto en Stitch (`list_projects` / `create_project`).
2. Definir un **Design System** (`create_design_system` + `update_design_system`) en **Dark Mode** de alto contraste, optimizado para turnos largos de monitoreo (sin fatiga visual, semántica clara de severidad: Crítico/Rojo, Atención/Ámbar, Tránsito/Azul, Confiable/Verde).
3. Generar y validar las 4 pantallas base en Stitch (`generate_screen_from_text`):
   - **Login del Operador** (desktop + tablet).
   - **Consola de Monitoreo en Tiempo Real (HITL)**: cola izquierda de clientes con badge de estado, visor central con ráfaga progresiva 1..15 frames, panel derecho con datos del cliente, botón prominente **"Conectar en Tiempo Real"** y botonera de veredicto rápido.
   - **Vista de Conexión en Vivo**: stream de cámara en tiempo real + controles de captura y escalamiento de alarma.
   - **Métricas de Precisión Comercial**: porcentaje de falsos positivos de YOLO11n, tiempos de respuesta del operador.

### Fase 1: Consola HITL (50% Agente / 50% Humano)
1. **Autenticación de Empleados**:
   - Login con JWT emitido por `central_server`, protección de rutas y cierre de sesión automático.
2. **Instalación PWA & Notificaciones**:
   - `manifest.webmanifest` + Service Worker para instalar la consola como app de escritorio/tablet y emitir notificaciones incluso si la pestaña está en segundo plano.
3. **Feed en Tiempo Real (`useOperatorSocket`)**:
   - Mostrar tarjeta de evento apenas `edge_client` detecta humano (`EVENT_CREATED`), con cliente, cámara y hora.
   - Ir renderizando los frames `1..15` en vivo conforme llegan (`EVENT_FRAME_RECEIVED`) sin recargar la página.
4. **Acción del Operador**:
   - Botón **"Conectar en Tiempo Real"** para solicitar el stream en vivo de esa cámara cuando el operador necesite confirmar visualmente.
   - Botonera con atajos de teclado para clasificar en < 3 segundos:
     - `[1] Falso Positivo` (no había humano)
     - `[2] Tránsito / Calle` (persona pasó de largo sin riesgo)
     - `[3] Persona de Confianza` (residente / autorizado)
     - `[4] Confirmar Amenaza / Alarma` (escalamiento inmediato)

### Fase 2: Asistencia Biométrica y Escala (20 a 100+ Clientes por Operador)
1. **Filtro Inteligente por Resultado de IA**:
   - Los eventos `TRUSTED_IGNORED` desaparecen de la cola de alerta sonora y pasan a pestaña silenciosa de auditoría.
   - Priorización automática en el tope de la cola para `KNOWN_INTRUDER`, `NO_FACE_15S` y detecciones de amenazas (pasamontañas, pinzas corta-cadenas).
2. **Gestión Biométrica y Búsqueda Multi-Cámara**:
   - Vista por cliente para dar de alta/gestionar **Personas de Confianza** a partir de rostros capturados.
   - Buscador de intrusos: al seleccionar un rostro desconocido o sospechoso, mostrar en qué otras cámaras o residencias del sistema ha sido detectado por similitud vectorial (`pgvector`).

---

## 4. Criterios de Aceptación (Checklist)
- [ ] Todas las pantallas diseñadas y validadas previamente en **Stitch MCP** con tokens documentados en `docs/stitch/`.
- [ ] PWA instalable en Chrome/Edge (Lighthouse PWA checks sin errores bloqueantes).
- [ ] Latencia visual < 300 ms al recibir nuevos eventos o frames vía WebSocket.
- [ ] Operación fluida con atajos de teclado para clasificar múltiples eventos seguidos sin usar solo el mouse.
- [ ] Responsive validado en Desktop (estación de monitoreo) y Tablet/Móvil (supervisión de guardia) mediante el subagente `browser`.

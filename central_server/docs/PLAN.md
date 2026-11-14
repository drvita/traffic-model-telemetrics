# Plan de Implementación — `central_server` (FastAPI + Redis + `pgvector`)

## 1. Visión del Servicio

`central_server` es el núcleo de orquestación e inteligencia centralizada del sistema multi-cliente. Permite que un operador humano supervise simultáneamente de 20 a 100 residencias/clientes:
- En **Fase 1**, recibe detecciones humanas prefiltradas desde las Raspberry Pi 5 (`edge_client`), almacena los frames en tiempo real, coordina las colas en Redis y notifica vía WebSocket a la PWA (`central_dashboard`) para validación **50% Agente / 50% Humano (HITL)**.
- En **Fase 2**, ejecuta workers en paralelo sobre colas Redis (2 a 8 workers escalables) con los modelos ONNX de detección facial, liveness y reconocimiento biométrico (`det_500m.onnx`, `2.7_80x80_MiniFASNetV2.onnx`, `w600k_mbf.onnx`) respaldados por `pgvector`, además de deducción de intenciones/amenazas y búsqueda de intrusos entre múltiples cámaras.

---

## 2. Arquitectura Objetivo

```text
central_server/
├── docs/
│   ├── PLAN.md
│   └── RESPONSABILIDADES.md
├── models/                        # Modelos ONNX (no versionados en git si son pesados)
│   ├── det_500m.onnx              # SCRFD detección facial + landmarks
│   ├── 2.7_80x80_MiniFASNetV2.onnx# Anti-spoofing / liveness
│   └── w600k_mbf.onnx             # MobileFaceNet / ArcFace (embedding 512d)
├── app/
│   ├── api/
│   │   ├── v1/
│   │   │   ├── auth.py            # Login JWT operadores
│   │   │   ├── events.py          # Ingesta desde edge_client + veredicto HITL
│   │   │   ├── clients.py         # Alta de clientes, cámaras y dispositivos edge
│   │   │   ├── faces.py           # Catálogo de confianza e historial de intrusos (Fase 2)
│   │   │   └── live_stream.py     # Señalización / proxy para ver cámara en vivo
│   │   └── health.py              # /api/health (Postgres + pgvector + Redis)
│   ├── core/
│   │   ├── config.py              # Settings Pydantic
│   │   ├── security.py            # JWT operadores + verificación X-Api-Key de edge
│   │   └── database.py            # SQLAlchemy Async + pgvector
│   ├── models/                    # Modelos ORM (Client, EdgeDevice, Operator, Event, EventFrame, FaceEmbedding)
│   ├── schemas/                   # Esquemas Pydantic request/response
│   ├── services/
│   │   ├── redis_queue.py         # Productor/consumidor Redis Streams o Lists (2-8 colas)
│   │   ├── storage.py             # Guardado de frames JPEG (local / S3 / MinIO)
│   │   └── ws_manager.py          # Gestor de conexiones WebSocket por operador
│   ├── workers/                   # Consumidores asíncronos (Fase 2)
│   │   ├── face_pipeline.py       # det_500m -> MiniFASNetV2 -> w600k_mbf -> pgvector
│   │   └── threat_analyzer.py     # Evaluación de los 3 eventos + objetos de amenaza
│   └── main.py
├── alembic/                       # Migraciones SQL
├── tests/
├── Dockerfile
└── requirements.txt
```

---

## 3. Plan por Fases

### Fase 1: Ingesta, Colas Redis, HITL y Tiempo Real (50% Agente / 50% Humano)
1. **Esquema Base en PostgreSQL 15 (`pgvector`)**:
   - Tablas: `clients`, `edge_devices`, `cameras`, `operators`, `events`, `event_frames`, `operator_verdicts`.
   - Preparar desde el inicio la columna `embedding vector(512)` en `face_identities` (aunque se llene en Fase 2).
2. **Autenticación Dual**:
   - `operators`: Login con email/password -> JWT (`Authorization: Bearer ...`) para entrar a la PWA.
   - `edge_devices`: Autenticación por `X-Device-Id` + `X-Api-Key` hasheada en BD.
3. **Flujo de Ingesta Progresiva (Ráfaga 1..15)**:
   - `POST /api/v1/events`: Crea registro en estado `RECEIVING_FRAMES` y emite evento WebSocket `EVENT_CREATED` al dashboard.
   - `POST /api/v1/events/{event_id}/frames`: Guarda el JPEG de alta resolución, actualiza progreso (`frames_received`) y emite WebSocket `EVENT_FRAME_RECEIVED` con la URL del frame para que el operador vea la secuencia en vivo conforme llega cada segundo.
4. **Cola de Atención y Veredicto Humano**:
   - El empleado en `central_dashboard` revisa las imágenes (o abre conexión en tiempo real con la cámara del cliente) y registra su veredicto (`POST /api/v1/events/{event_id}/verdict`):
     - `FALSE_POSITIVE` (no había humano / error de YOLO11n -> útil para medir precisión real comercial).
     - `TRANSIT_BENIGN` (persona en tránsito por banqueta/calle sin riesgo).
     - `TRUSTED_PERSON` (residente o personal autorizado; en Fase 1 sirve para etiquetar dataset).
     - `CONFIRMED_THREAT` (intruso / alarma escalada).
5. **Puente de Conexión en Vivo**:
   - Coordinar señalización (ej. WebRTC vía `go2rtc`/`MediaMTX` o relay MJPEG/WebSocket autenticado) cuando el operador da clic en **"Ver cámara en tiempo real"**.

### Fase 2: Asistencia Biométrica ONNX + Reglas de 3 Eventos + Intenciones
1. **Workers Escalables en Redis (2 a 8 colas)**:
   - Cada frame recibido se encola en Redis (`queue:face_eval`). Los workers procesan de 2 a 4 frames clave por segundo conforme llegan.
2. **Pipeline Biométrico ONNX**:
   - **`det_500m.onnx` (SCRFD)**: Detecta rostro y 5 landmarks; alinea y recorta a 112x112 px (solo si el tamaño y nitidez cumplen umbral mínimo).
   - **`2.7_80x80_MiniFASNetV2.onnx`**: Verifica que sea un rostro real (anti-spoofing / evitar falsas identificaciones por fotos o reflejos).
   - **`w600k_mbf.onnx`**: Extrae el vector facial de 512 dimensiones L2-normalizado.
   - **Búsqueda en `pgvector` (distancia coseno `<=>`)**:
     - Comparar contra `face_identities` con `status = 'TRUSTED'` del `client_id` dueño de la cámara.
     - Comparar contra `face_identities` con `status = 'INTRUDER'` o `'SUSPECT'` en **todo el sistema** (búsqueda cross-cámara / multi-residencia).
3. **Máquina de Estados para los 3 Eventos Propuestos**:
   - **Evento Tipo A — Rostro Identificado**:
     - Si coincide con **Persona de Confianza** (`similarity >= umbral`): marcar evento como `AUTO_IGNORED_TRUSTED` y **suprimir notificación/sonido** al operador (queda solo en auditoría).
     - Si coincide con **Intruso Previo / Sospechoso**: elevar prioridad a `CRITICAL`, adjuntar historial de otras cámaras donde apareció y alertar de inmediato.
     - Si es **Rostro Nuevo Desconocido**: almacenar su embedding en `pgvector` para rastreo en otras cámaras y enviar a revisión prioritaria del operador (quien podrá marcarlo como *Confiable* o *Intruso*).
   - **Evento Tipo B — 15s Presente sin Rostro Obtenido**:
     - Se completaron los 15 segundos, el humano sigue en el foco (`person_present = true`), pero `det_500m` no logró capturar rostro válido (de espaldas, capucha, pasamontañas).
     - Disparar alerta `HIGH_NO_FACE_15S` al operador.
   - **Evento Tipo C — Salida de Foco sin Rostro**:
     - El humano salió del encuadre antes de los 15 segundos (`is_final = true`, `person_present = false`) y no se obtuvo rostro.
     - Disparar evento `LOW_EXITED_NO_FACE` (cola de baja prioridad / tránsito probable).
4. **Deducción de Intenciones y Amenazas (Segunda Etapa)**:
   - Sobre el recorte HD de la persona, correr modelo secundario (YOLO custom o VLM/clasificador) para detectar: pasamontañas/rostro cubierto intencionalmente, pinzas corta-cadenas, palancas, mochilas en zonas restringidas o merodeo prolongado.

---

## 4. Criterios de Aceptación (Checklist)
- [ ] `/api/health` confirma conexión activa a PostgreSQL (`pgvector` habilitado) y Redis 7.2.
- [ ] Ingesta de evento + 15 frames consecutivos con latencia de API < 150 ms por petición.
- [ ] Notificación WebSocket a operadores conectados en < 200 ms desde la recepción del evento/frame.
- [ ] Registro completo de veredictos humanos para calcular tasa de falsos positivos de YOLO11n en campo.
- [ ] En Fase 2: consulta vectorial en `pgvector` < 20 ms y supresión automática de alertas para rostros de confianza.

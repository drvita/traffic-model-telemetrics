# ARCHITECTURE.md — Smart Surveillance (Edge + Central HITL + MCP)

> Arquitectura del monorepo **Smart Surveillance** (licencia Apache 2.0, uso comercial permitido).
> Demuestra una **Arquitectura Distribuida Híbrida Edge–Central + Event-Driven (Redis / WebSockets)** con asistencia **HITL (*Human-in-the-Loop*)** y servidor **MCP** para consultas agénticas.

---

## 1. Definición del Problema y Restricciones

### Problema de negocio
Monitorear cámaras de seguridad 24/7 con personas mirando pantallas es costoso, propenso a fatiga y difícil de escalar. Este sistema reemplaza la observación continua:
1. Un **nodo ligero local (`edge_client/`)** instalado en casa/oficina (Raspberry Pi 5 o PC sin hibernar) inspecciona las cámaras periódicamente o por movimiento y envía únicamente los eventos relevantes hacia la API central.
2. El **servidor central (`central_server/`)** desplegado en otro servidor o en la nube evalúa las imágenes con IA más potente, clasifica el nivel de riesgo (`LOW`, `MEDIUM`, `HIGH`, `CRITICAL`) y encola notificaciones.
3. La **consola web (`central_dashboard/`)** presenta los riesgos al operador humano (HITL) para una segunda evaluación (**Confirmar relevante** vs. **Falso positivo**; las acciones posteriores no se almacenan en esta versión).
4. Un **servidor MCP (Model Context Protocol)** de solo lectura permite a agentes externos responder preguntas puntuales (por ejemplo: *"¿cuántas evaluaciones se enviaron hoy de la cámara 4?"* o *"muéstrame imágenes de riesgos altos y medios"*).

### Actores y casos de uso críticos
| Actor | Interacción | Casos de uso críticos |
| :--- | :--- | :--- |
| **Nodo Edge (`edge_client/`)** | HTTPS + API Key → `central_server` | 1. Leer cámaras configuradas (RTSP), filtrar movimiento/presencia localmente y enviar ráfagas relevantes con buffer offline SQLite. |
| **Operador Humano (HITL)** | `central_dashboard/` (PWA) | 2. Recibir alertas en tiempo real (WebSocket), inspeccionar imágenes y clasificar cada evento como relevante o error/falso positivo. |
| **Agente IA Externo** | Servidor MCP (Streamable HTTP) | 3. Consultar eventos por severidad con imágenes, detalles de evidencia y estadísticas por cámara/fecha. |
| **Evaluador Demo (sin cámara)** | `docker-compose` + simulador | 4. Levantar el plano central y ejecutar un simulador de eventos/ráfagas para probar el flujo completo en segundos sin hardware RTSP ni RPi 5. |

### Restricciones reales
- **Despliegue físicamente separado:** `edge_client/` corre en una máquina local (Raspberry Pi 5 / PC sin hibernar) y `central_server/` + `central_dashboard/` + `postgres` + `redis` corren en otro servidor o en la nube.
- **Ligereza en el Edge:** Modelos livianos (OpenCV + YOLO11n) y envío de ráfagas bajo demanda para ahorrar ancho de banda.
- **MCP seguro y solo lectura:** Las tools MCP validan entradas con Pydantic, devuelven timestamps ISO 8601 con timezone y exigen API Key / token.
- **Licencia permisiva comercial:** Apache 2.0.

---

## 2. Principios Rectores y *Trade-offs*

| Prioridad | Atributo de Calidad | Cómo se materializa | *Trade-off* aceptado |
| :--- | :--- | :--- | :--- |
| 1 | **Eficiencia en el Edge** | Filtrado local en RPi 5 con OpenCV + YOLO11n y spool offline SQLite antes de subir a la nube. | Requiere configuración de red/API Key en el nodo local. |
| 2 | **Desacople Event-Driven** | Redis Streams/PubSub + workers desacoplan ingesta HTTP de evaluación IA y emisión por WebSocket. | Mayor complejidad operativa que un script síncrono (justificada por ráfagas concurrentes). |
| 3 | **Claridad HITL** | El operador solo valida si la evaluación IA es correcta o un error (sin flujos burocráticos extra). | Las acciones operativas posteriores no se persisten en el alcance actual. |
| 4 | **Interoperabilidad Agéntica (MCP)** | Servidor MCP de solo lectura sobre la misma capa de servicios que usa el dashboard. | Superficie de consulta adicional protegida por API Key. |

---

## 3. Estilo Arquitectónico (Macro e Interno)

- **Nivel Macro — Arquitectura Distribuida Híbrida Edge–Central + Event-Driven:**
  Dos planos de despliegue independientes:
  - **Plano Edge / Local (`edge_client/`):** `docker-compose.edge.yml` o `venv` + `systemd` en Raspberry Pi 5 / PC local.
  - **Plano Central / Nube (`docker-compose.yml`):** `postgres` (`pgvector:pg15`), `redis` (`7.2-alpine`), `central_server` (API + Workers + MCP Server) y `central_dashboard` (Next.js 16 PWA).
- **Nivel Interno por Servicio:**
  - `edge_client/`: Pipeline modular de visión (`capture → motion/YOLO filter → spool SQLite → transport HTTPS`).
  - `central_server/`: Capas claras (`api + mcp → services → models/storage`) + `workers/` asíncronos (ONNX Runtime + `pgvector`).
  - `central_dashboard/`: Next.js 16 App Router PWA (diseñado y validado con Stitch MCP).

---

## 4. Stack, Patrones, Fitness Functions y 12-Factor

- **Stack:** Python 3.11+, OpenCV, YOLO11n (Edge); FastAPI, SQLAlchemy Async, Alembic, Redis 7.2, PostgreSQL 15 + `pgvector`, ONNX Runtime, MCP Streamable HTTP (Central); Next.js 16, React 19, TypeScript, Tailwind CSS (Dashboard).
- **Patrones de datos y migraciones:** `Repository`, migraciones versionadas/reversibles con **Alembic** (*Expand & Contract*) incluyendo `pgvector`, y `StoragePort` (disco local hoy → S3/R2 mañana).
- **Patrones de aplicación:** `Producer–Consumer` (Redis), `Pub/Sub` (WebSockets), `Store-and-Forward` (`edge_buffer.db` offline), `Adapter` y `Dependency Injection`.
- **Fitness Functions:**
  - `central_server/`: `ruff check .`, `lint-imports` (fronteras de capas), `pytest -q`, `GET /api/health`.
  - `edge_client/`: `compileall`, `pytest -q`.
  - `central_dashboard/`: `npm run lint`, `npx tsc --noEmit`, `npm run build`.
- **Cloud-Ready (12-Factor):** Configuración por variables de entorno (`.env.example` por servicio), logs estructurados a `stdout`, procesos centralizados *stateless* (estado en Postgres/Redis/Storage) y healthchecks reales.

---

## 5. Diagramas C4 y Secuencia (Mermaid)

### C4 Nivel 1 — Diagrama de Contexto
```mermaid
flowchart TB
    Cams["Camaras RTSP (Hogar / Oficina)"]
    Edge["Plano Edge: edge_client (Raspberry Pi 5 / PC local)"]
    Central["Plano Central / Nube: Smart Surveillance (API + Workers + MCP + Dashboard)"]
    Operator["Operador Humano (HITL)"]
    Agent["Agente IA Externo (Cliente MCP)"]

    Cams -->|"Sub-stream / Snapshot RTSP"| Edge
    Edge -->|"HTTPS + API Key (rafagas relevantes)"| Central
    Central -->|"Alertas en tiempo real (WebSocket / PWA)"| Operator
    Operator -->|"Valida: Relevante o Falso Positivo"| Central
    Agent -->|"Consultas solo lectura (MCP Streamable HTTP)"| Central
```

### C4 Nivel 2 — Contenedores y Separación de Despliegue
```mermaid
flowchart TB
    subgraph Local["Plano Local / Casa (Raspberry Pi 5 o PC sin hibernar)"]
        EdgeSvc["edge_client (OpenCV + YOLO11n + Spool SQLite)"]
    end

    subgraph Cloud["Plano Central / Servidor o Nube (docker-compose.yml)"]
        API["central_server (FastAPI + Workers + MCP Server)"]
        Dash["central_dashboard (Next.js 16 PWA)"]
        PG["PostgreSQL 15 + pgvector"]
        Redis["Redis 7.2 (Colas + Pub/Sub)"]
    end

    EdgeSvc -->|"POST /api/v1/events (HTTPS + API Key)"| API
    API --> PG
    API --> Redis
    Dash -->|"REST + WebSocket"| API
```

### C4 Nivel 3 — Componentes Internos de `central_server`
```mermaid
flowchart LR
    Ingest["API REST Ingesta"]
    MCP["Servidor MCP (Solo Lectura)"]
    Services["Servicios de Dominio (Eventos, Riesgos, Estadisticas)"]
    Queue["Redis Queue / PubSub"]
    Worker["Workers IA (Evaluacion ONNX)"]
    WS["WebSocket Manager"]
    DB["SQLAlchemy Async + pgvector"]
    Storage["Storage (Evidencias)"]

    Ingest --> Services
    Ingest --> Queue
    Queue --> Worker
    Worker --> Services
    Worker --> WS
    MCP --> Services
    Services --> DB
    Services --> Storage
```

### Secuencia 1 — Edge → Central → Operador HITL
```mermaid
sequenceDiagram
    actor H as Operador HITL
    participant E as edge_client (RPi 5)
    participant A as central_server (API)
    participant R as Redis + Workers IA
    participant DB as PostgreSQL + pgvector
    participant D as central_dashboard (PWA)

    E->>E: Revisa camara, filtra movimiento y confirma persona (YOLO11n)
    E->>A: Envia reporte e imagenes (HTTPS + API Key)
    A->>DB: Persiste evento PENDING + imagenes
    A->>R: Encola tarea de evaluacion
    R->>R: Evalua riesgo y etiqueta severidad (LOW/MEDIUM/HIGH/CRITICAL)
    R->>DB: Actualiza riesgo y etiquetas
    R->>D: Emite alerta en tiempo real (WebSocket)
    D-->>H: Muestra riesgo e imagenes
    H->>D: Marca Relevante (CONFIRMED) o Error (FALSE_POSITIVE)
    D->>A: Actualiza estado HITL
    A->>DB: Persiste evaluacion humana
```

### Secuencia 2 — Consultas de Agente Externo vía MCP
```mermaid
sequenceDiagram
    actor AG as Agente IA Externo
    participant MCP as Servidor MCP (Streamable HTTP)
    participant SVC as Servicios central_server
    participant DB as PostgreSQL + Storage

    AG->>MCP: get_camera_stats(camera_id="4", date_from="hoy")
    MCP->>MCP: Valida API Key y esquema Pydantic
    MCP->>SVC: Consulta agregada por camara y fecha
    SVC->>DB: SELECT COUNT(*) GROUP BY severity, status
    DB-->>SVC: Resultados
    SVC-->>MCP: Respuesta JSON + timestamps ISO 8601
    MCP-->>AG: Conteo y desglose por riesgo

    AG->>MCP: list_risk_events(severity="HIGH", limit=5)
    MCP->>SVC: Consulta eventos de alto riesgo
    SVC->>DB: Lee eventos y referencias de imagen
    DB-->>SVC: Eventos + URLs de evidencia
    SVC-->>MCP: Lista estructurada
    MCP-->>AG: Eventos con enlaces a imagenes
```

---

## 6. Siguientes Pasos (Cadena de Skills)

1. **`software-factory-harness`**: Configurado en `./AGENTS.md`, `./.agents/` y `./02-docs/` (ignorado en Git).
2. **`changelog-generator`**: Usar en `SPEC-011` para mantener `CHANGELOG.md` bajo Keep a Changelog 1.1.0.

# Arquitectura de Base de Datos, Migraciones y Resiliencia (`rec-cam`)

## 1. Estrategia Dual: PostgreSQL (`pgvector`) en Central + SQLite WAL en Edge

Para garantizar **cero pérdida de eventos** si una residencia pierde conexión a internet y **cero duplicación** al sincronizar:
1. **`edge_client` (Raspberry Pi 5):** No requiere instalar ningún motor externo. Utiliza **SQLite 3 embebido** (`data/edge_buffer.db`) con `PRAGMA journal_mode=WAL` y un spool local de imágenes JPEG (`data/spool/frames/`).
   - Al detectar un humano con YOLO11n, `edge_client` genera un `client_event_uuid` (UUID v4) y guarda primero el evento y cada frame localmente.
   - Si no hay internet, los registros quedan en estado `PENDING_CREATE` / `PENDING` con backoff exponencial (`retry_count`, `next_retry_at`).
   - En cuanto se confirma el envío en `central_server`, `mark_frame_sent_and_cleanup()` elimina el archivo JPEG temporal para proteger la microSD.
2. **`central_server` (API FastAPI):** Persiste en **PostgreSQL 15 + `pgvector`** con restricciones de idempotencia:
   - `events.client_event_uuid` es `UNIQUE` -> reintentos de la Raspberry Pi por timeouts devuelven el mismo `event_id` sin duplicar alertas.
   - `event_frames` tiene `UNIQUE(event_id, sequence_number)` -> reintentos de frames individuales son idempotentes.

---

## 2. Diagrama Entidad-Relación (PostgreSQL + `pgvector`)

```mermaid
erDiagram
    CLIENTS ||--o{ EDGE_DEVICES : posee
    CLIENTS ||--o{ CAMERAS : tiene
    CLIENTS ||--o{ FACE_IDENTITIES : "confianza aislada"
    CLIENTS ||--o{ EVENTS : genera
    EDGE_DEVICES ||--o{ CAMERAS : administra
    EDGE_DEVICES ||--o{ EVENTS : reporta
    CAMERAS ||--o{ EVENTS : origina
    FACE_IDENTITIES ||--o{ EVENTS : "coincide en"
    EVENTS ||--o{ EVENT_FRAMES : contiene
    EVENTS ||--o{ OPERATOR_VERDICTS : recibe
    OPERATORS ||--o{ OPERATOR_VERDICTS : emite
    OPERATORS ||--o{ FACE_IDENTITIES : etiqueta

    FACE_IDENTITIES {
        uuid id PK
        uuid client_id FK "NULL solo para INTRUDER global"
        string category "TRUSTED | INTRUDER | SUSPECT | UNKNOWN"
        vector_512 embedding "w600k_mbf.onnx (HNSW coseno)"
    }
    EVENTS {
        uuid id PK
        uuid client_event_uuid UK "Idempotencia desde Edge"
        string status "RECEIVING_FRAMES | PENDING_REVIEW | AUTO_IGNORED_TRUSTED | RESOLVED"
        string outcome "PENDING | IDENTIFIED_TRUSTED | IDENTIFIED_INTRUDER | UNKNOWN_FACE | NO_FACE_15S | EXITED_NO_FACE"
        string priority "CRITICAL | HIGH | MEDIUM | LOW | IGNORED"
    }
    EVENT_FRAMES {
        uuid id PK
        uuid event_id FK
        int sequence_number "1..15 (UNIQUE con event_id)"
        vector_512 frame_embedding
        float liveness_score "MiniFASNetV2"
    }
```

---

## 3. Migraciones Automáticas con Alembic y Script `run.py`

### `central_server/run.py`
Al arrancar el contenedor (`CMD ["python", "run.py"]`):
1. Verifica carpetas `STORAGE_DIR` (`/app/storage/events`) y `MODELS_DIR` (`/app/models`).
2. Espera con reintentos a que **PostgreSQL (`pgvector`)** y **Redis** estén aceptando conexiones.
3. Ejecuta automáticamente `python -m alembic upgrade head` (desactivable con `AUTO_MIGRATE=false`).
4. Verifica disponibilidad de los modelos ONNX de Fase 2 y levanta `uvicorn app.main:app`.

### Comandos Manuales Útiles (Alembic)
```bash
cd central_server
# Crear una nueva migración tras modificar app/models/entities.py
alembic revision --autogenerate -m "descripcion_del_cambio"
# Aplicar migraciones manualmente
alembic upgrade head
# Ver historial
alembic history
```

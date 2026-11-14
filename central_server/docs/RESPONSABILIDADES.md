# Responsabilidades y Contratos — `central_server`

## 1. Rol en la Arquitectura

`central_server` es el **Cerebro Central, Orquestador de Colas y Motor de Persistencia**. Conecta decenas/cientos de nodos `edge_client` con los operadores humanos en `central_dashboard`.

---

## 2. Qué SÍ es responsabilidad de `central_server`

1. **Gestión Multi-Tenant y Seguridad**:
   - Autenticar cada nodo `edge_client` (`X-Device-Id` / `X-Api-Key`) y asociarlo a un `client_id`.
   - Autenticar operadores humanos mediante JWT y control de acceso por rol (Operador, Supervisor, Admin).
2. **Ingesta de Eventos y Almacenamiento de Evidencia**:
   - Recibir eventos humanos y su secuencia de frames HD (1..15) desde los nodos Raspberry Pi 5.
   - Almacenar imágenes de evidencia de forma ordenada y servirlas bajo endpoints autenticados.
3. **Orquestación de Colas en Redis**:
   - Desacoplar la ingesta HTTP de las tareas de procesamiento pesado mediante colas en Redis (`redis:7.2-alpine`), permitiendo escalar entre 2 y 8 workers según la carga.
4. **Distribución en Tiempo Real (WebSockets)**:
   - Empujar actualizaciones instantáneas al `central_dashboard` cuando inicia un evento, llega cada nuevo frame o cambia la prioridad.
   - Coordinar solicitudes de vista en vivo entre el operador y el `edge_client`.
5. **Auditoría y Métricas HITL (Fase 1)**:
   - Persistir cada veredicto del operador humano (`FALSE_POSITIVE`, `TRANSIT_BENIGN`, `TRUSTED_PERSON`, `CONFIRMED_THREAT`) para medir la precisión comercial real del sistema.
6. **Biometría Facial y Análisis de Amenazas (Fase 2)**:
   - Ejecutar `det_500m.onnx`, `2.7_80x80_MiniFASNetV2.onnx` y `w600k_mbf.onnx`.
   - Consultar/almacenar embeddings de 512 dimensiones en `pgvector/pgvector:pg15`.
   - Aplicar las reglas de los 3 estados (rostro confiable ignorado, 15s sin rostro, salida sin rostro) y búsqueda multi-cámara.

---

## 3. Qué NO es responsabilidad de `central_server`

- **NO se conecta directamente por RTSP a los NVR domésticos** (las cámaras están detrás de la LAN/NAT del cliente; esa conexión es exclusiva de `edge_client`).
- **NO procesa video continuo 24/7** de todos los clientes; solo procesa eventos disparados por humanos confirmados.
- **NO renderiza interfaz gráfica** (esa responsabilidad recae totalmente en `central_dashboard` PWA).
- **NO dispara sirenas ni llama a autoridades de forma 100% autónoma** sin validación o regla explícita supervisada por el operador humano (Human-in-the-Loop).

---

## 4. Contratos Salientes hacia `central_dashboard` (WebSockets)

Endpoint: `WS /ws/operator?token=<JWT>`

### Mensaje `EVENT_CREATED`
```json
{
  "type": "EVENT_CREATED",
  "payload": {
    "event_id": "evt_01J...",
    "client_id": "cli_042",
    "client_name": "Residencia Norte #42",
    "camera_channel": 6,
    "camera_label": "Acceso Principal",
    "status": "RECEIVING_FRAMES",
    "priority": "MEDIUM",
    "detected_at": "2026-11-14T13:00:00Z"
  }
}
```

### Mensaje `EVENT_FRAME_RECEIVED`
```json
{
  "type": "EVENT_FRAME_RECEIVED",
  "payload": {
    "event_id": "evt_01J...",
    "sequence_number": 4,
    "frame_url": "/api/v1/events/evt_01J.../frames/4",
    "person_present": true,
    "face_match": null
  }
}
```

### Mensaje `EVENT_AI_DECISION` (Fase 2 / Cierre de ráfaga)
```json
{
  "type": "EVENT_AI_DECISION",
  "payload": {
    "event_id": "evt_01J...",
    "outcome": "NO_FACE_15S | EXITED_NO_FACE | TRUSTED_IGNORED | UNKNOWN_FACE | KNOWN_INTRUDER",
    "priority": "CRITICAL | HIGH | MEDIUM | LOW | IGNORED",
    "matched_identity_id": null,
    "threat_tags": ["balaclava_suspected"]
  }
}
```

---

## 5. Dependencias de Infraestructura

- **PostgreSQL 15 + `pgvector`**: Almacenamiento transaccional y búsqueda vectorial de rostros (`VECTOR(512)` con índice HNSW/IVFFlat).
- **Redis 7.2**: Broker de colas de procesamiento (`2..8` workers) y Pub/Sub para sincronizar WebSockets entre réplicas de FastAPI.

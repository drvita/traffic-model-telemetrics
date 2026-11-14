# Responsabilidades y Contratos — `edge_client`

## 1. Rol en la Arquitectura

`edge_client` es el **Sensor y Filtro Perimetral** desplegado en la red local del cliente (Raspberry Pi 5). Es el único componente con acceso directo a la LAN privada del grabador NVR/XVR Dahua.

---

## 2. Qué SÍ es responsabilidad de `edge_client`

1. **Ingesta RTSP y CGI local**:
   - Mantener conexiones persistentes a los sub-streams (`subtype=1`) de las cámaras configuradas (`RTSP_CAMS`).
   - Reconectar automáticamente ante caídas de red local o reinicios del NVR.
2. **Detección económica de movimiento**:
   - Ejecutar `MOG2` / diferencia de cuadros en OpenCV a bajo costo de CPU.
   - Aplicar debounce por cámara para evitar tormentas de eventos por el mismo suceso.
3. **Clasificación humana local (YOLO11n)**:
   - Evaluar frames con movimiento usando `yolo11n` (`person`, clase 0).
   - Descartar todo evento que no contenga personas con confianza suficiente.
4. **Captura y transmisión de ráfaga HD**:
   - Al confirmar humano, abrir flujo `subtype=0` (Mainstream) o snapshot HD y transmitir **1 frame/segundo durante 15 segundos** al `central_server`, adjuntando metadatos (`event_id`, `frame_index`, `bbox`, `confidence`, `person_still_present`).
5. **Tolerancia a fallos de internet**:
   - Encolar localmente eventos/imágenes si falla la conectividad hacia la nube y sincronizar al recuperar conexión.
6. **Puente de video bajo demanda**:
   - Exponer o empujar temporalmente el stream de una cámara específica hacia el relay del `central_server` únicamente cuando un operador humano lo solicite.

---

## 3. Qué NO es responsabilidad de `edge_client`

- **NO ejecuta reconocimiento facial** (`det_500m`, `MiniFASNetV2`, `w600k_mbf` viven exclusivamente en `central_server`).
- **NO almacena bases de datos de rostros ni listas de personas de confianza**.
- **NO deduce intenciones ni clasifica amenazas complejas** (pasamontañas, pinzas corta-cadenas).
- **NO decide si se dispara una alarma o notificación al cliente final**; solo reporta evidencia humana confirmada.
- **NO almacena video histórico permanente**; únicamente mantiene un buffer temporal de respaldo ante desconexiones.

---

## 4. Contratos de Comunicación (Salientes hacia `central_server`)

### Autenticación
Todas las peticiones HTTP incluyen:
- `X-Device-Id`: identificador único de la Raspberry Pi 5 (ej. `rpi5-cliente-001`).
- `X-Api-Key`: token secreto por dispositivo.

### 1) Iniciar Evento Humano
`POST /api/v1/events`
```json
{
  "client_event_uuid": "uuid-v4-generado-en-edge",
  "device_id": "rpi5-cliente-001",
  "camera_channel": 6,
  "detected_at": "2026-11-14T13:00:00Z",
  "confidence": 0.84,
  "bbox": [120, 45, 310, 480],
  "model": "yolo11n"
}
```
Respuesta esperada: `201 Created` con `{"event_id": "..."}`.

### 2) Enviar Frame de Ráfaga (1 a 15)
`POST /api/v1/events/{event_id}/frames` (`multipart/form-data`)
- `file`: imagen JPEG en alta resolución (`subtype=0`).
- `sequence_number`: entero `1..15`.
- `captured_at`: timestamp ISO-8601 UTC.
- `person_present`: booleano (indica si YOLO local sigue viendo persona en ese segundo).
- `is_final`: booleano (`true` si completó los 15s o si la persona salió de cuadro y se cierra el evento).

### 3) Heartbeat de Salud
`POST /api/v1/devices/heartbeat`
```json
{
  "device_id": "rpi5-cliente-001",
  "cpu_temp_c": 54.2,
  "cpu_percent": 32.5,
  "ram_percent": 41.0,
  "cameras_online": [1, 2, 3, 6],
  "cameras_offline": []
}
```

---

## 5. SLAs y Restricciones de Hardware

- **Hardware objetivo**: Raspberry Pi 5 (4GB u 8GB RAM, ARM64).
- **Capacidad objetivo**: 4 a 12 cámaras IP/Dahua por nodo.
- **Latencia de inferencia YOLO11n**: < 80 ms por frame en CPU ARM64.
- **Uso de red en reposo**: ~0 kbps hacia internet (solo heartbeat cada 60s).

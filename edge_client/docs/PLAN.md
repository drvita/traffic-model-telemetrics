# Plan de Implementación — `edge_client` (Raspberry Pi 5)

## 1. Visión del Servicio

`edge_client` es el nodo inteligente instalado en la residencia o negocio del cliente (Raspberry Pi 5). Su función es actuar como **filtro perimetral de bajo costo**: lee los sub-streams RTSP de 4 a 12 cámaras Dahua (conectadas al NVR/XVR local), detecta movimiento mediante OpenCV o eventos nativos Dahua, valida localmente con **YOLO11n** si existe presencia humana (`person`), y únicamente cuando se confirma un humano envía una ráfaga en alta resolución al `central_server`.

De esta forma se evita enviar video continuo 24/7 a la nube y se eliminan falsas alarmas climáticas, de mascotas o sombras antes de consumir ancho de banda y cómputo en `central_server`.

---

## 2. Reutilización del Código Prototipo Existente (`edge_client/src/`)

El repositorio ya cuenta con módulos validados contra un grabador Dahua real:
- **`src/detectVc.py`**: Implementa lectura multi-cámara por hilos sobre `subtype=1`, sustracción de fondo `cv2.createBackgroundSubtractorMOG2`, filtro de área mínima (`AREA_MINIMA = 1500`), debounce (`DEBOUNCE_SEGUNDOS = 4`), ráfagas en cola (`cola_clasificacion`) y un worker único (`yolo_worker_loop`) que evita saturar la CPU de la Raspberry Pi 5.
- **`src/events.py`**: Implementa suscripción persistente HTTP Digest a `/cgi-bin/eventManager.cgi?action=attach&codes=...` para capturar `SmartMotionHuman` / `VideoMotion` y validar en flujo RTSP.
- **`src/config/settings.py`**: Gestiona variables `.env`, múltiples canales (`RTSP_CAMS`) y autodetección de plataforma (`IS_MAC`, `IS_RASPBERRYPI`).
- **`src/check.py`, `src/logs.py`, `src/validate.py`, `src/schedule.py`**: Scripts de diagnóstico y consulta CGI/RPC2 para grabadores Dahua.

---

## 3. Arquitectura Objetivo

```text
edge_client/
├── docs/
│   ├── PLAN.md
│   └── RESPONSABILIDADES.md
├── models/
│   ├── yolo11n.pt              # Modelo base de desarrollo/exportación
│   └── yolo11n_ncnn_model/     # Exportación optimizada ARM64 (RPi 5) / ONNX
├── src/
│   ├── config/settings.py
│   ├── capture/
│   │   ├── rtsp_reader.py      # Lector resiliente con reconexión automática (substream/mainstream)
│   │   └── dahua_events.py     # Suscripción opcional a SmartMotionHuman del XVR
│   ├── vision/
│   │   ├── motion_filter.py    # MOG2 ligero sobre substream (subtype=1)
│   │   └── yolo_worker.py      # Cola única de inferencia YOLO11n (clase 0: person)
│   ├── transport/
│   │   ├── burst_sender.py     # Captura mainstream (subtype=0) a 1 FPS x 15s + envío HTTP
│   │   ├── offline_queue.py    # Buffer SQLite/disco si cae internet
│   │   └── live_relay.py       # Puente RTSP -> central_server bajo demanda del operador
│   └── main.py                 # Orquestador headless systemd/Docker
├── tests/
├── Dockerfile
├── requirements.txt
└── .env.example
```

---

## 4. Plan por Fases

### Fase 1: Filtro Humano + Ráfaga 15s + Conexión en Vivo (50% Agente / 50% Humano)
1. **Refactorizar `detectVc.py` en módulos (`capture/`, `vision/`, `transport/`)**:
   - Mantener un hilo lector por cámara en `subtype=1` (resolución ligera ~360p/480p).
   - Aplicar `MOG2` + morfología + área mínima de contorno para detectar cambios reales.
   - Opcionalmente escuchar `SmartMotionHuman` vía `eventManager.cgi` como disparador complementario.
2. **Validación Local con YOLO11n**:
   - Exportar `yolo11n.pt` a formato **ONNX** o **NCNN** para maximizar FPS en ARM64 (Raspberry Pi 5) con `imgsz=320` o `640` y clase filtrada `[0]` (`person`).
   - El worker único (`yolo_worker.py`) procesa las ráfagas de movimiento secuencialmente o en mini-lotes para no superar ~60-70% de CPU.
3. **Disparo de Evento y Ráfaga HD (1 FPS x 15s)**:
   - Al confirmar `person` con confianza `>= CONF_THRESHOLD`:
     - Solicitar creación de evento al `central_server`: `POST /api/v1/events` (enviando `device_id`, `camera_id`, `timestamp`, `confidence`, `bbox`).
     - Abrir temporalmente el flujo en alta resolución (`subtype=0`) o capturar snapshots JPEG directos desde el grabador Dahua (`snapshot.cgi` o frame RTSP mainstream) a razón de **1 imagen por segundo durante 15 segundos** (o hasta completar 15 frames).
     - Enviar cada frame inmediatamente a `POST /api/v1/events/{event_id}/frames` para que el operador los vea llegar en tiempo real en la PWA.
4. **Resiliencia Offline**:
   - Si `central_server` no responde, guardar los JPEG y metadatos en cola local (SQLite + carpeta temporal con límite de disco FIFO) y reintentar con backoff exponencial.
5. **Streaming en Vivo Bajo Demanda**:
   - Escuchar comandos del servidor (vía WebSocket saliente o polling ligero) para retransmitir el flujo RTSP de una cámara específica cuando un monitorista dé clic en **"Ver en tiempo real"**.

### Fase 2: Optimización Edge y Pre-análisis
1. **Cuantización y Aceleración**:
   - Benchmarking en Raspberry Pi 5 entre `NCNN` (INT8/FP16) y `ONNX Runtime` con ARM NEON para soportar hasta 12 cámaras simultáneas con baja temperatura y latencia < 60 ms/frame.
2. **Recorte Inteligente y Tracking Local**:
   - Enviar junto con el frame HD las coordenadas normalizadas de todas las personas detectadas y su tracking ID local para ayudar al `central_server` a saber si el sujeto sigue en escena o salió del encuadre (eventos de 15s vs salida temprana).
3. **Telemetría (Heartbeat)**:
   - Enviar métricas cada 60s al `central_server`: temperatura CPU RPi5, uso RAM, estado online/offline de cada canal RTSP, FPS procesados.

---

## 5. Criterios de Aceptación (Checklist)
- [ ] El servicio corre en modo headless dentro de Docker y de forma nativa en Raspberry Pi 5 (ARM64).
- [ ] Maneja 4 a 12 canales RTSP sin fugas de memoria ni bloqueo ante desconexiones de cámara.
- [ ] Descarta movimientos sin clase `person` localmente (0 envíos HTTP en falsos positivos de viento/mascotas).
- [ ] Ante confirmación humana, inicia el envío de frames HD al `central_server` en < 1.5 segundos desde la detección.
- [ ] Supera corte temporal de red almacenando eventos pendientes y reenviándolos al reconectar.

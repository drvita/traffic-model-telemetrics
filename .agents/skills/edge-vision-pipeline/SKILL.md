---
name: edge-vision-pipeline
description: >-
  Guía técnica para desarrollar y optimizar edge_client en Raspberry Pi 5 (ARM64) y Mac:
  ingesta RTSP Dahua (subtype=1 vs subtype=0), filtro MOG2, inferencia local YOLO11n,
  envío de ráfaga HD 1 FPS x 15s hacia central_server y cola offline.
---

# Edge Vision Pipeline (`edge_client`)

## Principios de Ingeniería en el Edge
1. **Doble Stream Dahua:**
   - Monitoreo continuo **siempre** sobre Substream (`subtype=1`, baja resolución) para decodificar 4 a 12 cámaras sin saturar la Raspberry Pi 5.
   - Alta resolución (`subtype=0` o `snapshot.cgi`) **únicamente** tras confirmar clase `person` con YOLO11n.
2. **Filtro en Cascada Económico:**
   - Etapa 1 (casi 0 CPU): `cv2.createBackgroundSubtractorMOG2` o evento `SmartMotionHuman` del grabador (`cgi-bin/eventManager.cgi`).
   - Etapa 2 (worker secuencial único): `yolo11n` filtrado a `classes=[0]` (`person`). En producción ARM64 priorizar exportación a **NCNN** o **ONNX Runtime** sobre `.pt` crudo.
3. **Ráfaga Controlada (15 Segundos):**
   - Al confirmar humano: registrar evento en `central_server` (`POST /api/v1/events`) y enviar 1 frame HD/segundo hasta llegar a 15 frames o detectar que el humano salió del cuadro (`is_final=true`, `person_present=false`).
4. **Resiliencia:**
   - Cada hilo RTSP debe reconectar con backoff ante pérdida de señal del grabador.
   - Si falla la red hacia `central_server`, guardar frames en buffer local acotado en disco/SQLite y reintentar al restablecer conexión.
5. **Reutilización:**
   - Partir de los módulos existentes en `edge_client/src/detectVc.py`, `edge_client/src/events.py` y `edge_client/src/config/settings.py`.

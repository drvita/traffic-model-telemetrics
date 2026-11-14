# Edge Client (`edge_client`) — Nodo Raspberry Pi 5

Módulo perimetral encargado de conectarse al NVR/cámaras Dahua del cliente, filtrar movimiento en tiempo real con mínimo consumo de CPU, confirmar presencia humana localmente con **YOLO11n**, y enviar ráfagas de imágenes en alta resolución (1 FPS durante 15 segundos) al `central_server`.

## Código Prototipo Existente (`src/`)

- `src/detectVc.py`: Pipeline multi-cámara por hilos con `cv2.createBackgroundSubtractorMOG2`, cola unificada de inferencia YOLO (`yolo_worker_loop`), y selección automática de dispositivo (`mps` en Mac, `cpu` en Raspberry Pi).
- `src/events.py`: Suscripción HTTP Digest al stream de eventos Dahua (`/cgi-bin/eventManager.cgi`), filtro con `yolo11n.pt` y descarga de clips vía `loadfile.cgi` + `ffmpeg`.
- `src/config/settings.py`: Configuración desde `.env` y autodetección de hardware (`IS_MAC`, `IS_RASPBERRYPI`).
- `src/validate.py`, `src/logs.py`, `src/check.py`, `src/schedule.py`: Utilidades de validación RPC2/CGI y consulta de eventos SMD en grabadores Dahua.
- `src/main.py`, `src/core/`: Prototipo original de tracking por polígonos y exportación CSV.

## Documentación de Arquitectura y Plan

- [docs/PLAN.md](docs/PLAN.md) — Plan de implementación (Fase 1 y Fase 2).
- [docs/RESPONSABILIDADES.md](docs/RESPONSABILIDADES.md) — Contratos, SLAs y límites de responsabilidad.

## Ejecución Local (Desarrollo / Pruebas)

```bash
cd edge_client
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # ajustar credenciales Dahua y CENTRAL_API_URL
python src/detectVc.py
```

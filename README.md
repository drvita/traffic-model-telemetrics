# Traffic Model Telemetrics (Rec-Cam)

Sistema profesional de telemetría de tráfico utilizando visión artificial con YOLOv11. Este proyecto permite monitorear flujos vehiculares y peatonales a través de cámaras RTSP o USB, registrando entradas en zonas específicas y exportando los datos a CSV para su posterior análisis.

## Características

- **Detección y Tracking**: Utiliza YOLOv11 para seguimiento persistente de objetos.
- **Zonificación**: Define múltiples áreas de interés (Zona A, Zona B) para detectar el sentido del movimiento.
- **Detección de Hardware**: Ajusta automáticamente el modelo (Small vs Nano) dependiendo de si se ejecuta en Mac o Raspberry Pi.
- **Modo Headless**: Configurable para ejecutarse sin interfaz gráfica en servidores o sistemas embebidos.
- **Skip Frames**: Optimización de recursos procesando solo cuadros intercalados.
- **Respaldo USB**: Si la configuración RTSP falla o es incompleta, el sistema intenta usar la cámara USB por defecto.

## Estructura del Proyecto

```text
rec-cam/
├── src/
│   ├── config/settings.py  # Configuraciones globales
│   ├── core/
│   │   ├── detector.py     # Lógica de YOLO
│   │   └── tracker.py      # Lógica de seguimiento y zonas
│   ├── utils/
│   │   ├── video_utils.py  # Herramientas de dibujo y FPS
│   │   └── storage_utils.py # Persistencia en CSV
│   └── main.py             # Punto de entrada
├── data/                   # Archivos de salida (CSV)
├── .env                    # Variables de entorno
├── requirements.txt        # Dependencias
└── README.md
```

## Instalación

1. Clona el repositorio.
2. Crea un entorno virtual:
   ```bash
   python -m venv venv
   source venv/bin/activate  # En Mac/Linux
   ```
3. Instala las dependencias:
   ```bash
   pip install -r requirements.txt
   ```

## Configuración

Crea un archivo `.env` en la raíz con las siguientes variables:

```env
# Configuración RTSP
RTSP_HOSTNAME=tu_ip
RTSP_TYPE_VIDEO=1
RTSP_USER=tu_usuario
RTSP_PASS=tu_password
RTSP_CAM=6

# Configuración de Rendimiento
SKIP_FRAMES=0         # 0 o 1 para procesar todo, >1 para saltar frames
CONF_THRESHOLD=0.25   # Umbral de confianza
APP_ENV=development   # development o production
SHOW_VIDEO=true       # true o false
```

## Ejecución

Para iniciar el sistema:

```bash
python src/main.py
```

- En modo video: Presiona **'q'** para salir y guardar datos.
- En modo headless: Usa **Ctrl+C** para terminar el proceso de forma segura.

## Datos de Salida

Los resultados se guardan en `data/tracked.csv` con el siguiente formato:
`unique_id, category, zone, timestamp`

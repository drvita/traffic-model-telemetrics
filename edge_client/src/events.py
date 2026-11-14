from __future__ import annotations
import requests
from requests.auth import HTTPDigestAuth
import sys
import os
import time
import threading
import subprocess
from datetime import datetime, timedelta
import cv2
from ultralytics import YOLO

# Importación correcta según la estructura de tu proyecto
from src.config.settings import (
    HOSTNAME, TYPE_VIDEO, RTSP_USER, RTSP_PASS, RTSP_CAM, CONF_THRESHOLD, IS_RASPBERRYPI
)

# El grabador dispara "SmartMotionHuman" (detección inteligente de humano) para
# esta cámara, no "VideoMotion" clásico -- confirmado en pruebas con codes=[All].
# Dejamos varios códigos cubiertos por si otros canales/cámaras usan detección clásica.
codigos_compatibles = "[SmartMotionHuman,SmartMotionVehicle,VideoMotion,VideoLoss,VideoBlind,AlarmLocal]"

# Archivo donde se guarda cada evento con su timestamp exacto, para poder
# reconstruir después "a qué minuto" ocurrió cada detección.
LOG_PATH = "eventos_detectados.log"

# Configuración de captura automática de clips ante eventos de movimiento humano
CLIPS_DIR = "clips"
PRE_SECONDS = 5   # segundos ANTES del evento a incluir
POST_SECONDS = 15   # segundos DESPUÉS del evento a incluir
MARGEN_SEGURIDAD = 3  # margen extra de espera para asegurar que el tramo ya esté escrito en disco
os.makedirs(CLIPS_DIR, exist_ok=True)

# Conversión automática a .mov (reproducible nativo en Mac/QuickTime).
# Requiere ffmpeg instalado (en Mac: brew install ffmpeg).
CONVERTIR_A_MOV = True
BORRAR_DAV_ORIGINAL = True  # borra el .dav una vez que la conversión a .mov fue exitosa

# YOLO11n ubicado en la raíz del proyecto
YOLO_MODEL_PATH = "yolo11n.pt"
_yolo_model = None
_yolo_lock = threading.Lock()
_yolo_eval_lock = threading.Lock()  # Evita saturar la CPU en Raspberry Pi con inferencias simultáneas

def obtener_modelo_yolo() -> YOLO:
    """Carga el modelo local yolo11n.pt una sola vez de forma thread-safe."""
    global _yolo_model
    with _yolo_lock:
        if _yolo_model is None:
            print("[YOLO] Cargando modelo local 'yolo11n.pt' desde la raíz...")
            _yolo_model = YOLO(YOLO_MODEL_PATH)
    return _yolo_model


def convertir_a_mov(dav_path: str) -> str | None:
    """Convierte el .dav descargado a .mov reproducible en Mac (video sin recodificar,
    etiquetado como hvc1 para compatibilidad nativa con QuickTime en HEVC/H.265,
    y audio a AAC ya que QuickTime no soporta el G711 que usa Dahua)."""
    mov_path = dav_path.rsplit(".", 1)[0] + ".mov"
    cmd = [
        "ffmpeg", "-y", "-i", dav_path,
        "-c:v", "copy",
        "-tag:v", "hvc1",
        "-c:a", "aac",
        "-movflags", "+faststart",
        mov_path,
    ]
    try:
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return mov_path
    except FileNotFoundError:
        print("[CLIP] ffmpeg no está instalado o no está en el PATH (en Mac: brew install ffmpeg)")
        return None
    except subprocess.CalledProcessError as e:
        print(f"[CLIP] ffmpeg falló al convertir: {e}")
        return None


def descargar_clip(event_dt: datetime):
    """Descarga un clip .dav de [event_dt - PRE_SECONDS, event_dt + POST_SECONDS]
    usando loadfile.cgi, que arma el segmento cruzando bloques de grabación si hace falta."""
    start_dt = event_dt - timedelta(seconds=PRE_SECONDS)
    end_dt = event_dt + timedelta(seconds=POST_SECONDS)

    # Esperamos a que el grabador ya haya escrito a disco el tramo final antes de pedirlo
    espera = (end_dt - datetime.now()).total_seconds() + MARGEN_SEGURIDAD
    if espera > 0:
        time.sleep(espera)

    start_str = start_dt.strftime("%Y-%m-%d %H:%M:%S")
    end_str = end_dt.strftime("%Y-%m-%d %H:%M:%S")
    filename = os.path.join(CLIPS_DIR, f"clip_{event_dt.strftime('%Y%m%d_%H%M%S')}.dav")

    url_clip = (
        f"http://{HOSTNAME}/cgi-bin/loadfile.cgi"
        f"?action=startLoad&channel={RTSP_CAM}"
        f"&startTime={start_str}&endTime={end_str}&subtype=0"
    )

    print(f"\n[CLIP] Descargando {start_str} → {end_str} ...")
    try:
        with requests.get(url_clip, auth=auth, stream=True, timeout=60) as r:
            if r.status_code != 200:
                print(f"[CLIP] Error HTTP {r.status_code} al descargar clip")
                return
            with open(filename, "wb") as f:
                for chunk in r.iter_content(chunk_size=65536):
                    if chunk:
                        f.write(chunk)
        print(f"[CLIP] Guardado: {filename}")

        if CONVERTIR_A_MOV:
            mov_path = convertir_a_mov(filename)
            if mov_path:
                print(f"[CLIP] Convertido: {mov_path}")
                if BORRAR_DAV_ORIGINAL:
                    os.remove(filename)
    except requests.exceptions.RequestException as e:
        print(f"[CLIP] Error al descargar clip: {e}")


# Definición de clases COCO para vehículos y animales
CLASES_VEHICULOS = {1, 2, 3, 5, 7}  # bicycle, car, motorcycle, bus, truck
CLASES_ANIMALES = {14, 15, 16, 17, 18, 19, 20, 21, 22, 23}  # bird, cat, dog, horse, sheep, cow, etc.


def validar_con_yolo_y_descargar(event_dt: datetime):
    """Valida mediante YOLO11n si hay presencia humana en el flujo RTSP durante el evento.
    Si se detecta un humano (clase 0 'person'), procede a descargar y convertir el clip.
    Si se detecta un vehículo o animal, reporta el hallazgo pero descarta la descarga."""

    # En Raspberry Pi usamos el sub-stream (subtype=1) para minimizar decodificación y ancho de banda
    subtype_val = 1 if IS_RASPBERRYPI else TYPE_VIDEO
    rtsp_url = f"rtsp://{RTSP_USER}:{RTSP_PASS}@{HOSTNAME}/cam/realmonitor?channel={RTSP_CAM}&subtype={subtype_val}"
    
    print(f"\n[YOLO] Evento capturado. Validando presencia humana en flujo RTSP (Subtype={subtype_val})...")

    # En Raspberry Pi evaluamos 1 de cada 4 frames y resolución 320; en Mac 1 de cada 2 y 640.
    stride = 4 if IS_RASPBERRYPI else 2
    img_size = 320 if IS_RASPBERRYPI else 640

    model = obtener_modelo_yolo()
    cap = cv2.VideoCapture(rtsp_url)
    
    if not cap.isOpened():
        print("[YOLO] Error: No se pudo conectar al flujo RTSP para validar. Descargando clip por seguridad...")
        descargar_clip(event_dt)
        return

    humano_confirmado = False
    confianza_maxima = 0.0
    vehiculos_detectados = set()
    animales_detectados = set()
    max_frames_a_inspeccionar = 60  # inspecciona hasta 60 frames (~3-5 segundos)
    frames_leidos = 0

    try:
        with _yolo_eval_lock:
            while frames_leidos < max_frames_a_inspeccionar and not humano_confirmado:
                ret, frame = cap.read()
                if not ret:
                    break
                
                frames_leidos += 1
                if frames_leidos % stride != 0:
                    continue

                results = model.predict(frame, verbose=False, conf=CONF_THRESHOLD, imgsz=img_size)
                for r in results:
                    if r.boxes:
                        for box in r.boxes:
                            cls_id = int(box.cls[0])
                            conf = float(box.conf[0])
                            nombre_clase = model.names.get(cls_id, str(cls_id))
                            
                            if cls_id == 0:  # Clase 0 = 'person' en modelo COCO
                                humano_confirmado = True
                                confianza_maxima = max(confianza_maxima, conf)
                                break
                            elif cls_id in CLASES_VEHICULOS:
                                vehiculos_detectados.add(nombre_clase)
                            elif cls_id in CLASES_ANIMALES:
                                animales_detectados.add(nombre_clase)
    finally:
        cap.release()

    if humano_confirmado:
        print(f"[YOLO] ¡HUMANO CONFIRMADO! (Confianza: {confianza_maxima:.1%}). Procediendo a descargar y convertir clip...")
        descargar_clip(event_dt)
    else:
        detalles = []
        if vehiculos_detectados:
            detalles.append(f"vehículo ({', '.join(sorted(vehiculos_detectados))})")
        if animales_detectados:
            detalles.append(f"animal ({', '.join(sorted(animales_detectados))})")

        if detalles:
            print(f"[YOLO] Evento descartado: Se detectó {' y '.join(detalles)}, pero no se detectó humano.")
        else:
            print("[YOLO] Evento descartado: No se detectó humano, vehículo ni animal en la escena.")


url_eventos = f"http://{HOSTNAME}/cgi-bin/eventManager.cgi?action=attach&codes={codigos_compatibles}"
auth = HTTPDigestAuth(RTSP_USER, RTSP_PASS)

def main():
    print("=======================================================")
    print(" INICIANDO AUDITORÍA DE EVENTOS ESTÁNDAR EN TIEMPO REAL ")
    print(f" Conectando a: {HOSTNAME}")
    print(f" Códigos a validar: {codigos_compatibles}")
    print(" Validante de Inteligencia: YOLO11n (yolo11n.pt local)")
    print("=======================================================\n")
    print("-> Intentando abrir el flujo persistente (Stream)...")
    
    try:
        # stream=True mantiene el canal de red abierto indefinidamente
        with requests.get(url_eventos, auth=auth, stream=True, timeout=None) as response:
            
            if response.status_code != 200:
                print(f" Error de conexión. Código HTTP: {response.status_code}")
                print(response.text)
                return
                
            print("-> [CONECTADO] El grabador aceptó la suscripción.")
            print("-> PRUEBA DE CAMPO: Pasa frente a la cámara o genera un evento de movimiento.\n")
            
            # Leer el flujo continuo línea por línea
            for linea in response.iter_lines():
                if linea:
                    texto_evento = linea.decode('utf-8', errors='ignore')
                    
                    # Filtramos los headers de empaquetado HTTP para ver la data cruda limpia
                    if any(header in texto_evento for header in ["Content-Length", "Content-Type", "Boundary"]):
                        continue
                        
                    timestamp_local = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                    # Guardamos el evento con timestamp local exacto (minuto/segundo)
                    with open(LOG_PATH, "a", encoding="utf-8") as f:
                        f.write(f"{timestamp_local}\t{texto_evento}\n")

                    # Al iniciar un evento de movimiento, primero validamos con YOLO11n sin mostrar video.
                    # Si YOLO detecta a una persona (clase 0), se procede con la descarga y conversión.
                    if texto_evento.startswith("Code=SmartMotionHuman;action=Start") \
                            or texto_evento.startswith("Code=VideoMotion;action=Start"):
                        evento_dt = datetime.now()
                        threading.Thread(
                            target=validar_con_yolo_y_descargar, args=(evento_dt,), daemon=True
                        ).start()
                    
    except requests.exceptions.RequestException as e:
        print(f"\nSe perdió la conexión con el XVR: {e}")
    except KeyboardInterrupt:
        print("\nEscucha finalizada por el usuario (Ctrl+C).")
        sys.exit(0)

if __name__ == "__main__":
    main()
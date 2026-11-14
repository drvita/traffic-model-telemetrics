import sys
import os
import cv2
import time
import math
import queue
import threading
from datetime import datetime
import numpy as np
import torch
from ultralytics import YOLO

# Asegurar que el directorio raíz esté en el path de Python
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.config.settings import (
    HOSTNAME, TYPE_VIDEO, RTSP_USER, RTSP_PASS, RTSP_CAM, RTSP_CAMS,
    SHOW_VIDEO, FRAME_RESIZE, MODEL_NAME, CONF_THRESHOLD,
    TARGET_CLASSES, IS_MAC, IS_RASPBERRYPI, mask_rtsp_url, validate_config
)
from src.vision.yolo_worker import configure_torch_runtime

# Desactivar NNPACK en arquitecturas donde no aplica (ARM64/Docker) antes de crear el modelo
configure_torch_runtime(torch)

# --- Parámetros ajustables para Multi-Cámara ---
AREA_MINIMA = 1500          # Área mínima (px) de contorno para contar como movimiento real
DEBOUNCE_SEGUNDOS = 4        # Tiempo mínimo (seg) entre notificaciones por canal
SUBTYPE_LIVIANO = 1         # Substream ligero (1) para consumo ultra bajo de CPU
FRAMES_RAFAGA = 6           # Número de frames consecutivos en ráfaga para validar con YOLO
IMGSZ_INFERENCIA = 640      # Resolución óptima de entrada para YOLO

# Tamaño de cada celda en la cuadrícula (Grid)
TILE_W = 320
TILE_H = 240

# Selección de aceleración por hardware (MPS GPU para Mac, CPU para Raspberry Pi)
_device = "mps" if (IS_MAC and hasattr(torch.backends, 'mps') and torch.backends.mps.is_available()) else "cpu"
_yolo_model = None
_yolo_lock = threading.Lock()

# Buffer de frames compartidos para renderizado en Matriz Grid
dict_frames_grid = {}
dict_lock = threading.Lock()

# Cola centralizada de clasificación para todas las cámaras
cola_clasificacion = queue.Queue()


def obtener_modelo_yolo():
    """Carga diferida y thread-safe del modelo YOLO con aceleración por hardware."""
    global _yolo_model
    with _yolo_lock:
        if _yolo_model is None:
            print(f"[YOLO] Cargando modelo unificado '{MODEL_NAME}' en dispositivo '{_device.upper()}'...")
            _yolo_model = YOLO(MODEL_NAME)
    return _yolo_model


def yolo_worker_loop():
    """
    Consumidor unificado de inferencia YOLO.
    Procesa de forma secuencial las ráfagas recibidas desde cualquier cámara,
    evitando la saturación de memoria/CPU en la Raspberry Pi 5.
    """
    model = obtener_modelo_yolo()
    while True:
        try:
            tarea = cola_clasificacion.get()
            if tarea is None:
                break

            cam_id, timestamp, frames_rafaga = tarea
            max_conf_por_clase = {}

            for frame in frames_rafaga:
                results = model.predict(
                    frame,
                    conf=CONF_THRESHOLD,
                    imgsz=IMGSZ_INFERENCIA,
                    device=_device,
                    verbose=False
                )
                for r in results:
                    if r.boxes:
                        for box in r.boxes:
                            cls_id = int(box.cls[0])
                            conf = float(box.conf[0])
                            nombre_clase = str(model.names.get(cls_id, str(cls_id)))
                            nombre_lower = nombre_clase.lower()

                            if nombre_lower in TARGET_CLASSES and conf >= CONF_THRESHOLD:
                                if nombre_clase not in max_conf_por_clase or conf > max_conf_por_clase[nombre_clase]:
                                    max_conf_por_clase[nombre_clase] = conf

            if max_conf_por_clase:
                detalles = [
                    f"{clase} ({conf:.1%})"
                    for clase, conf in sorted(max_conf_por_clase.items(), key=lambda x: x[1], reverse=True)
                ]
                print(f"  └── 🔍 [CANAL #{cam_id} | YOLO {_device.upper()}] {timestamp} -> Objeto(s) de Interés: {', '.join(detalles)}")
            else:
                print(f"  └── ❓ [CANAL #{cam_id} | YOLO] {timestamp} -> Movimiento detectado pero sin objetos de interés con confianza ≥ {CONF_THRESHOLD:.0%}")

            cola_clasificacion.task_done()
        except Exception as e:
            print(f"  └── ⚠️ [YOLO WORKER ERROR] Error al procesar ráfaga: {e}")


def procesar_camara(cam_id):
    """
    Hilo individual para monitorear una cámara específica en tiempo real.
    Aplica MOG2 ligero y envía ráfagas a la cola unificada al detectar movimiento.
    """
    if validate_config():
        rtsp_url = f"rtsp://{RTSP_USER}:{RTSP_PASS}@{HOSTNAME}/cam/realmonitor?channel={cam_id}&subtype={SUBTYPE_LIVIANO}"
    else:
        rtsp_url = 0

    print(f"-> [CANAL #{cam_id}] Iniciando stream MOG2: {mask_rtsp_url(rtsp_url)}")
    cap = cv2.VideoCapture(rtsp_url)

    if not cap.isOpened() and rtsp_url != 0:
        print(f"-> [CANAL #{cam_id}] Error al abrir RTSP. Intentando USB 0...")
        cap = cv2.VideoCapture(0)

    if not cap.isOpened():
        print(f"-> [CANAL #{cam_id}] No se pudo abrir ninguna fuente.")
        return

    bg_subtractor = cv2.createBackgroundSubtractorMOG2(
        history=500, varThreshold=25, detectShadows=True
    )
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))

    ultimo_evento = 0.0
    recopilando_rafaga = False
    buffer_rafaga = []
    timestamp_evento = ""

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                time.sleep(2)
                cap.release()
                cap = cv2.VideoCapture(rtsp_url)
                continue

            if FRAME_RESIZE and isinstance(FRAME_RESIZE, tuple):
                frame_proc = cv2.resize(frame, FRAME_RESIZE)
            else:
                frame_proc = frame.copy()

            # Máscara MOG2 ligera
            fg_mask = bg_subtractor.apply(frame_proc)
            _, fg_mask = cv2.threshold(fg_mask, 200, 255, cv2.THRESH_BINARY)
            fg_mask = cv2.morphologyEx(fg_mask, cv2.MORPH_OPEN, kernel)
            fg_mask = cv2.dilate(fg_mask, kernel, iterations=2)

            contornos, _ = cv2.findContours(
                fg_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
            )
            contornos_validos = [c for c in contornos if cv2.contourArea(c) >= AREA_MINIMA]
            hay_movimiento = len(contornos_validos) > 0

            # Dibujar rectángulos de movimiento
            for c in contornos_validos:
                x, y, w, h = cv2.boundingRect(c)
                cv2.rectangle(frame_proc, (x, y), (x + w, y + h), (0, 255, 0), 2)

            # Actualizar frame en la matriz compartida
            with dict_lock:
                dict_frames_grid[cam_id] = (frame_proc.copy(), hay_movimiento)

            # Evento de movimiento por canal
            if hay_movimiento and not recopilando_rafaga and (time.time() - ultimo_evento) > DEBOUNCE_SEGUNDOS:
                ultimo_evento = time.time()
                timestamp_evento = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                print(f"\n[⚡ MOVIMIENTO DETECTADO - CANAL #{cam_id}] {timestamp_evento}")
                recopilando_rafaga = True
                buffer_rafaga = []

            if recopilando_rafaga:
                buffer_rafaga.append(frame_proc.copy())
                if len(buffer_rafaga) >= FRAMES_RAFAGA:
                    cola_clasificacion.put((cam_id, timestamp_evento, list(buffer_rafaga)))
                    recopilando_rafaga = False
                    buffer_rafaga = []

    except Exception as e:
        print(f"-> [CANAL #{cam_id}] Excepción en hilo de captura: {e}")
    finally:
        cap.release()


def construir_matriz_cuadricula(camaras):
    """
    Construye una matriz/cuadrícula dinámica (ej. 2x2 para 4 cámaras, 2x4 para 8 cámaras)
    ensamblando todos los frames activos.
    """
    num_cams = len(camaras)
    if num_cams == 0:
        return None

    cols = int(math.ceil(math.sqrt(num_cams)))
    rows = int(math.ceil(num_cams / cols))

    grid = np.zeros((rows * TILE_H, cols * TILE_W, 3), dtype=np.uint8)

    with dict_lock:
        copia_dict = dict(dict_frames_grid)

    for idx, cam_id in enumerate(camaras):
        r = idx // cols
        c = idx % cols

        y1, y2 = r * TILE_H, (r + 1) * TILE_H
        x1, x2 = c * TILE_W, (c + 1) * TILE_W

        if cam_id in copia_dict:
            frame_cam, mov = copia_dict[cam_id]
            tile = cv2.resize(frame_cam, (TILE_W, TILE_H))

            # Banner superior en cada celda
            color_borde = (0, 0, 255) if mov else (0, 255, 0)
            texto_banner = f"⚡ MOVIMIENTO C#{cam_id}" if mov else f"CANAL #{cam_id}"

            cv2.rectangle(tile, (0, 0), (TILE_W, 26), (0, 0, 0), -1)
            cv2.putText(tile, texto_banner, (8, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color_borde, 2)
        else:
            tile = np.zeros((TILE_H, TILE_W, 3), dtype=np.uint8)
            cv2.putText(tile, f"Conectando C#{cam_id}...", (20, TILE_H // 2), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)

        grid[y1:y2, x1:x2] = tile

    return grid


def main():
    mostrar_video = SHOW_VIDEO
    camaras = RTSP_CAMS
    print("===============================================================")
    print(f" SISTEMA DE VIGILANCIA MULTI-CÁMARA ({len(camaras)} CÁMARAS ACTIVA(S))")
    print(f" Canales a supervisar: {camaras}")
    print(f" Modo Visualización: {'CUADRÍCULA / MATRIZ GRID' if mostrar_video else 'HEADLESS (SIN GUI)'}")
    print(f" Modelo de Inteligencia: YOLO ({MODEL_NAME} en {_device.upper()})")
    print(f" Umbral de Confianza: >= {CONF_THRESHOLD:.0%}")
    print(f" Objetos de Interés: {', '.join(sorted(TARGET_CLASSES))}")
    print("===============================================================\n")

    # 1. Iniciar hilo trabajador de YOLO
    worker_thread = threading.Thread(target=yolo_worker_loop, daemon=True)
    worker_thread.start()

    # 2. Iniciar hilos de monitoreo MOG2 por cámara
    for cam_id in camaras:
        t = threading.Thread(
            target=procesar_camara,
            args=(cam_id,),
            daemon=True
        )
        t.start()

    print("-> Sistema iniciado. Presione Ctrl+C para salir.\n")

    # 3. Bucle Principal de Renderizado GUI (Matriz Cuadrícula)
    try:
        if mostrar_video:
            print("-> Renderizando ventana de Cuadrícula Matrix Grid...")
            while True:
                grid_frame = construir_matriz_cuadricula(camaras)
                if grid_frame is not None:
                    try:
                        cv2.imshow(f"Vigilancia Multi-Cámara ({len(camaras)} Canales)", grid_frame)
                        if cv2.waitKey(30) & 0xFF == ord("q"):
                            break
                    except cv2.error:
                        print("GUI deshabilitada automáticamente (Headless).")
                        mostrar_video = False
                time.sleep(0.03)
        else:
            while True:
                time.sleep(1)
    except KeyboardInterrupt:
        print("\nDeteniendo sistema multi-cámara...")
    finally:
        cv2.destroyAllWindows()



if __name__ == "__main__":
    main()
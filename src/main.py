import cv2
import sys
import os

# Asegurar que el directorio raíz esté en el path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.config.settings import (
    HOSTNAME, TYPE_VIDEO, RTSP_USER, RTSP_PASS, RTSP_CAM,
    SKIP_FRAMES, SHOW_VIDEO, FRAME_RESIZE, validate_config
)
from src.core.detector import YOLODetector
from src.core.tracker import TrafficTracker
from src.utils.video_utils import fps_set, draw_ui
from src.utils.storage_utils import save_to_csv

def main():
    source = 0
    if not validate_config():
        print("Configuración .env incompleta. Usando cámara USB 0 por defecto.")
    else:
        source = f"rtsp://{RTSP_USER}:{RTSP_PASS}@{HOSTNAME}/cam/realmonitor?channel={RTSP_CAM}&subtype={TYPE_VIDEO}"

    cap = cv2.VideoCapture(source)

    if not cap.isOpened() and source != 0:
        print(f"Error: No se puede abrir el video en {source}. Intentando cámara USB 0...")
        source = 0
        cap = cv2.VideoCapture(source)

    if not cap.isOpened():
        print("Error: No se pudo abrir ninguna fuente de video.")
        return

    detector = YOLODetector()
    tracker = TrafficTracker()
    
    frame_count = 0
    print(f"Iniciando tracking (Entorno: {os.getenv('APP_ENV', 'production')}, Video: {SHOW_VIDEO})...")

    try:
        while True:
            ret, frame = cap.read()
            if not ret:
                print("Error: No se puede leer el frame.")
                break
            
            frame_count += 1
            frame = cv2.resize(frame, FRAME_RESIZE)

            should_process = True
            if SKIP_FRAMES > 1 and frame_count % SKIP_FRAMES != 0:
                should_process = False

            if should_process:
                results = detector.track(frame)
                for result in results:
                    if result.boxes:
                        for box in result.boxes:
                            if box.id is not None:
                                tracker.process_box(box, frame, result.names)

            if SHOW_VIDEO:
                fps_set(cap, frame)
                counts = tracker.get_current_minute_counts()
                draw_ui(frame, counts)
                cv2.imshow("RTSP Video", frame)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break
                    
    except KeyboardInterrupt:
        print("\nInterrupción detectada por el usuario.")
    finally:
        print("Cerrando sistema...")
        save_to_csv(tracker.tracked_data)
        cap.release()
        cv2.destroyAllWindows()

if __name__ == "__main__":
    main()

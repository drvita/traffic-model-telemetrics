import cv2
from src.config.settings import FONT, FONT_SCALE, THICKNESS, AREA_CAM6_A, AREA_CAM6_B

def get_center(x1, y1, x2, y2):
    return (x1 + x2) // 2, (y1 + y2) // 2

def fps_set(cap, frame):
    fps = int(cap.get(cv2.CAP_PROP_FPS))
    fps_text = f"FPS: {fps}"
    cv2.putText(frame, fps_text, (10, 30), FONT, FONT_SCALE, (0, 255, 0), THICKNESS, cv2.LINE_AA)

def draw_ui(frame, counts):
    # Dibujar Polígonos
    cv2.polylines(frame, [AREA_CAM6_A], True, (0, 0, 255), 2)
    cv2.polylines(frame, [AREA_CAM6_B], True, (0, 255, 0), 2)
    
    # Dibujar Conteos
    y_offset = 60
    for name, count in counts.items():
        cv2.putText(frame, f"{name}: {count}", (10, y_offset), FONT, FONT_SCALE, (0, 0, 255), THICKNESS, cv2.LINE_AA)
        y_offset += 30

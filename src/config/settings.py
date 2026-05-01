import os
import platform
import numpy as np
from dotenv import load_dotenv
import cv2

load_dotenv()

# RTSP Config
HOSTNAME = os.getenv("RTSP_HOSTNAME")
TYPE_VIDEO = os.getenv("RTSP_TYPE_VIDEO")
RTSP_USER = os.getenv("RTSP_USER")
RTSP_PASS = os.getenv("RTSP_PASS")
RTSP_CAM = int(os.getenv("RTSP_CAM", "0"))

# Performance Config
SKIP_FRAMES = int(os.getenv("SKIP_FRAMES", "0"))
CONF_THRESHOLD = float(os.getenv("CONF_THRESHOLD", "0.4"))
MODEL_NAME = os.getenv("MODEL_NAME")
APP_ENV = os.getenv("APP_ENV", "production")
SHOW_VIDEO = os.getenv("SHOW_VIDEO", "true" if APP_ENV in ["development", "local"] else "false").lower() == "true"

# UI Config
FONT = cv2.FONT_HERSHEY_SIMPLEX
FONT_SCALE = 1
THICKNESS = 2
FRAME_RESIZE = (640, 640)

# Areas
AREA_CAM6_A = np.array([
    [56, 264],
    [76, 11],
    [302, 42],
    [290, 311]
])
AREA_CAM6_B = np.array([
    [295, 313],
    [304, 35],
    [621, 141],
    [618, 378]
])

# Hardware Detection
IS_MAC = platform.system() == "Darwin"
IS_RASPBERRYPI = False
try:
    with open("/sys/firmware/devicetree/base/model", "r") as f:
        if "Raspberry Pi" in f.read():
            IS_RASPBERRYPI = True
except:
    pass

if MODEL_NAME is None:
    MODEL_NAME = "yolo11s.pt" if IS_MAC else "yolo11n.pt"

def validate_config():
    if HOSTNAME is None or TYPE_VIDEO is None or RTSP_USER is None or RTSP_PASS is None:
        return False
    return True

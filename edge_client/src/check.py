import sys
import os
import requests
from requests.auth import HTTPDigestAuth

# Asegurar que el directorio raíz esté en el path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.config.settings import HOSTNAME, RTSP_USER, RTSP_PASS, RTSP_CAM

auth = HTTPDigestAuth(RTSP_USER, RTSP_PASS)

# IMPORTANTE: configManager.cgi indexa canales desde 0, así que el canal
# "humano" (RTSP_CAM, ej. 7) corresponde al índice RTSP_CAM - 1 (ej. 6).
idx = int(RTSP_CAM) - 1

url = f"http://{HOSTNAME}/cgi-bin/configManager.cgi?action=getConfig&name=MotionDetect[{idx}]"

def main():
    print(f"-> Consultando configuración de Motion Detection para canal {RTSP_CAM} (index {idx})...\n")

    r = requests.get(url, auth=auth)
    print(f"HTTP {r.status_code}")
    print(r.text)

if __name__ == "__main__":
    main()
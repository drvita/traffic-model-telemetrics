import sys
import os
import requests
from requests.auth import HTTPDigestAuth
from urllib.parse import urlencode, quote

# Asegurar que el directorio raíz esté en el path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.config.settings import HOSTNAME, RTSP_USER, RTSP_PASS, RTSP_CAM

auth = HTTPDigestAuth(RTSP_USER, RTSP_PASS)
idx = int(RTSP_CAM) - 1  # configManager indexa canales desde 0

# Ponemos el primer período de cada día (0=Domingo ... 6=Sábado) activo 24h.
# Dejamos los demás períodos [1]-[5] como están (deshabilitados), no hace falta tocarlos.
params = {
    f"MotionDetect[{idx}].EventHandler.TimeSection[{day}][0]": "1 00:00:00-06:00:00"
    for day in range(7)
}

# IMPORTANTE: requests codifica espacios como "+" por default en query strings,
# y el grabador NO lo decodifica de vuelta a espacio (lo guarda literal como "+").
# Forzamos que el espacio se codifique como %20 usando quote_via=quote.
query_string = urlencode(params, quote_via=quote, safe=":-")
url = f"http://{HOSTNAME}/cgi-bin/configManager.cgi?action=setConfig&{query_string}"

print(f"-> Corrigiendo horario (codificación %20) para canal {RTSP_CAM} (index {idx})...\n")
r = requests.get(url, auth=auth)
print(f"HTTP {r.status_code}")
print(r.text)
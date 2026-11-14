import sys
import os
import requests
from requests.auth import HTTPDigestAuth
import re

# Asegurar que el directorio raíz esté en el path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.config.settings import (
    HOSTNAME, RTSP_USER, RTSP_PASS, RTSP_CAM
)

base_url = f"http://{HOSTNAME}/cgi-bin/mediaFileFind.cgi"
auth = HTTPDigestAuth(RTSP_USER, RTSP_PASS)

def main():
    with requests.Session() as session:
        # PASO 1: Crear la sesión de búsqueda en el índice del XVR
        print("[1/3] Creando sesión de búsqueda...")
        res_create = session.get(f"{base_url}?action=factory.create", auth=auth)
        match_id = re.search(r"result=(\d+)", res_create.text)
    
        if not match_id:
            print("Error al crear sesión:", res_create.text)
            return
        
        search_id = match_id.group(1)
        print(f"-> Sesión creada exitosamente. ID: {search_id}")

        try:
            # PASO 2: Configurar parámetros nativos validados por tu grabador
            print(f"[2/3] Solicitando bloques de video de hoy para el Canal {RTSP_CAM}...")
            # NOTA: "condition.Types" (sin índice) y "condition.EventTypes" no son
            # parámetros válidos del API de Dahua -> el firmware los ignoraba y por
            # eso te devolvía TODOS los bloques de grabación continua (de ahí los
            # bloques de 1h exactos, sin relación a movimiento real).
            # La sintaxis correcta usa arrays indexados desde 0:
            #   condition.Types[0]  -> tipo de archivo ("dav" = video)
            #   condition.Events[0] -> código de evento (VideoMotion, AlarmLocal, etc.)
            params = {
                "action": "findFile",
                "object": search_id,
                "condition.Channel": RTSP_CAM,
                "condition.StartTime": "2026-08-05 00:00:00",
                "condition.EndTime": "2026-08-05 23:59:59",
                "condition.Types[0]": "dav",
                "condition.Events[0]": "SmartMotionHuman",
                "condition.Events[1]": "VideoMotion",
            }
        
            # Iniciar la indexación en la memoria del grabador
            res_find = session.get(base_url, params=params, auth=auth)
        
            # PASO 3: Recuperar y parsear la estructura nativa 'items'
            print("[3/3] Procesando y generando URLs de streaming...")
            url_next = f"{base_url}?action=findNextFile&object={search_id}&count=20"
            res_next = session.get(url_next, auth=auth)
        
            lineas = res_next.text.splitlines()
            eventos = {}
        
            # Expresión regular ajustada al formato nativo de tu Cooper: items[X].Campo
            # Agregamos "Events" para saber qué disparó ese bloque, ya que con el
            # filtro corregido esto ya no debería ser puro "General"/continuo.
            for linea in lineas:
                match = re.match(r"items\[(\d+)\]\.(StartTime|EndTime|Channel|Events\[\d+\])=(.*)", linea)
                if match:
                    idx, campo, valor = match.groups()
                    campo = "Events" if campo.startswith("Events") else campo
                    if idx not in eventos:
                        eventos[idx] = {}
                    eventos[idx][campo] = valor

            # Imprimir las rutas listas para procesar en OpenCV o FFmpeg
            if eventos:
                print(f"\n Se encontraron {len(eventos)} bloques de almacenamiento en el XVR:")
                for idx, datos in eventos.items():
                    start_raw = datos.get('StartTime')
                    end_raw = datos.get('EndTime')
                    ch_real = datos.get('Channel', RTSP_CAM)
                
                    if start_raw and end_raw:
                        # Formatear fechas para el protocolo RTSP Playback (Reemplazar caracteres por '_')
                        rtsp_start = start_raw.replace("-", "_").replace(" ", "_").replace(":", "_")
                        rtsp_end = end_raw.replace("-", "_").replace(" ", "_").replace(":", "_")
                    
                        # Estructura de reproducción remota Dahua
                        rtsp_url = f"rtsp://{RTSP_USER}:{RTSP_PASS}@{HOSTNAME}/cam/playback?channel={ch_real}&starttime={rtsp_start}&endtime={rtsp_end}"
                    
                        print(f"\n[Bloque #{int(idx)+1}] ------------------------------------------")
                        print(f"  Hora de Inicio en Disco: {start_raw}")
                        print(f"  Hora de Fin en Disco:    {end_raw}")
                        print(f"  Evento(s) asociado(s):   {datos.get('Events', 'N/D')}")
            else:
                print("\nNo se pudieron procesar los bloques. Verifica la respuesta cruda.")
            
        finally:
            # Cerrar sesión para liberar los recursos del XVR
            session.get(f"{base_url}?action=factory.close&object={search_id}", auth=auth)

if __name__ == "__main__":
    main()
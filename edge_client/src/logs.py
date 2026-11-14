import sys
import os
import requests
from requests.auth import HTTPDigestAuth
import json

# Asegurar que el directorio raíz esté en el path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.config.settings import (
    HOSTNAME, RTSP_USER, RTSP_PASS, RTSP_CAM, mask_rtsp_url
)

url_rpc = f"http://{HOSTNAME}/RPC2"
auth = HTTPDigestAuth(RTSP_USER, RTSP_PASS)

# Mantenemos los encabezados idénticos a los de tu navegador
headers = {
    'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
    'Accept': 'application/json, text/javascript, */*; q=0.01'
}

def enviar_rpc(metodo, parametros, id_peticion):
    """
    Envía la petición estructurando los campos de forma individual en el formulario
    para que requests los codifique automáticamente en formato clave=valor.
    """
    try:
        # Estructuramos el formulario tal y como viaja en la sección 'Payload' de tu consola web
        form_data = {
            "method": metodo,
            "params": json.dumps(parametros), # Dahua empaqueta los parámetros internos como texto dentro de la clave params
            "id": id_peticion
        }
        
        response = requests.post(url_rpc, data=form_data, auth=auth, headers=headers)
        
        if response.status_code == 200:
            return response.json()
        else:
            print(f"Error del Servidor ({response.status_code}): {response.text}")
            return None
    except requests.exceptions.RequestException as e:
        print(f"Error de conexión de red: {e}")
        return None

def main():
    print("[1/3] Creando buscador de eventos SMD en el XVR...")
    
    # Parámetros para inicializar el objeto buscador
    params_create = {
        "condition": {
            "Channel": RTSP_CAM,
            "StartTime": "2026-08-05 00:00:00",
            "EndTime": "2026-08-05 23:59:59",
            "ClassType": "Human"
        }
    }
    
    res_create = enviar_rpc("SmdDataFinder.factory.create", params_create, 131)
    if not res_create or "result" not in res_create:
        print("No se pudo inicializar la sesión de búsqueda inteligente.")
        if res_create:
            print("Respuesta:", res_create)
        return
        
    token = res_create["result"]
    print(f"-> Buscador creado con éxito. Token asignado: {token}")

    try:
        print("\n[2/3] Extrayendo lista de clips con el Token activo...")
        
        # Parámetros idénticos a los de tu captura de pantalla web
        params_find = {
            "Token": token,
            "Offset": 0,
            "Count": 100
        }
        
        res_find = enviar_rpc("SmdDataFinder.doFind", params_find, 132)
        
        if res_find and "result" in res_find and "list" in res_find["result"]:
            eventos = res_find["result"]["list"]
            print(f"-> ¡Éxito! Se encontraron {len(eventos)} eventos humanos detallados:")
            
            for idx, ev in enumerate(eventos):
                start = ev.get("StartTime")
                end = ev.get("EndTime")
                ch = ev.get("Channel")
                
                rtsp_start = start.replace("-", "_").replace(" ", "_").replace(":", "_")
                rtsp_end = end.replace("-", "_").replace(" ", "_").replace(":", "_")
                
                rtsp_url = f"rtsp://{RTSP_USER}:{RTSP_PASS}@{HOSTNAME}/cam/playback?channel={ch}&starttime={rtsp_start}&endtime={rtsp_end}"
                
                print(f"\n[Evento #{idx + 1}] ----------------------------------")
                print(f"  Rango del movimiento: {start} hasta {end}")
                print(f"  URL RTSP para tu IA: {mask_rtsp_url(rtsp_url)}")
        else:
            print("El grabador procesó la solicitud pero no devolvió registros.")
            print(json.dumps(res_find, indent=2))

    finally:
        print("\n[3/3] Destruyendo el buscador en el XVR para liberar memoria...")
        params_destroy = {
            "Token": token
        }
        enviar_rpc("SmdDataFinder.factory.destroy", params_destroy, 133)
        print("-> Sesión cerrada correctamente.")

if __name__ == "__main__":
    main()

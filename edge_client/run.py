from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

load_dotenv(BASE_DIR / ".env")

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] [edge_client] %(message)s",
)
logger = logging.getLogger("edge_client.run")


def ensure_directories() -> None:
    for rel in ("data", "data/spool/frames", "clips", "models"):
        (BASE_DIR / rel).mkdir(parents=True, exist_ok=True)
    logger.info("Directorios locales verificados.")


def run_local_migrations() -> None:
    from src.storage.sqlite_db import DEFAULT_DB_PATH, run_edge_migrations, set_state

    applied = run_edge_migrations(DEFAULT_DB_PATH)
    set_state("last_boot_utc", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), DEFAULT_DB_PATH)
    if applied:
        logger.info("Migraciones SQLite aplicadas: %s", applied)
    else:
        logger.info("Base SQLite WAL al día en %s", DEFAULT_DB_PATH)


def ensure_yolo_model() -> None:
    from src.config.settings import MODEL_NAME
    from src.vision.yolo_worker import configure_torch_runtime

    configure_torch_runtime()
    model_name = MODEL_NAME or "yolo11n.pt"
    model_path = BASE_DIR / model_name
    models_subdir_path = BASE_DIR / "models" / model_name
    if model_path.exists():
        logger.info("Modelo YOLO encontrado localmente: %s", model_path.name)
        return
    if models_subdir_path.exists():
        logger.info("Modelo YOLO encontrado localmente en models/: %s", models_subdir_path.name)
        return

    logger.info("Modelo %s no encontrado en disco; descargando/validando vía Ultralytics...", model_name)
    try:
        from ultralytics import YOLO

        YOLO(str(model_path if model_name.endswith(".pt") else model_name))
        logger.info("Modelo YOLO listo: %s", model_name)
    except Exception as exc:
        logger.warning("No se pudo pre-descargar el modelo %s (¿sin internet?): %s", model_name, exc)


def validate_environment() -> None:
    from src.config.settings import HOSTNAME, RTSP_CAMS, is_webcam_mode, validate_config

    if is_webcam_mode() or not validate_config():
        logger.info("Credenciales RTSP Dahua no definidas; modo Webcam local activo (WEBCAM_INDEX).")
    else:
        logger.info("Configuración Dahua verificada: host=%s canales=%s", HOSTNAME, RTSP_CAMS)


def main() -> None:
    logger.info("=== Iniciando boot de edge_client (Raspberry Pi 5 / Edge) ===")
    ensure_directories()
    run_local_migrations()
    validate_environment()

    skip_model_check = os.getenv("EDGE_SKIP_MODEL_CHECK", "false").lower() == "true"
    if not skip_model_check:
        ensure_yolo_model()

    from src.health_server import start_health_server

    start_health_server()

    mode = os.getenv("EDGE_MODE", "standby").lower()
    logger.info("Boot completo. Modo seleccionado: %s", mode)

    if mode == "pipeline":
        from src import main as edge_main

        edge_main.main()
    elif mode == "detectvc":
        from src import detectVc

        detectVc.main()
    elif mode == "events":
        from src import events

        events.main()
    else:
        logger.info("edge_client en modo standby (cambia EDGE_MODE=pipeline|detectvc|events cuando el agente esté listo).")
        try:
            while True:
                time.sleep(60)
        except KeyboardInterrupt:
            logger.info("Apagando edge_client de forma segura.")


if __name__ == "__main__":
    main()

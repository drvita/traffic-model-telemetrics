from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import redis
import uvicorn
from redis.exceptions import RedisError
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.core.config import get_settings  # noqa: E402
from app.core.security import _ensure_safe_jwt_secret  # noqa: E402
from app.services.dev_seed import seed_dev_data_sync  # noqa: E402

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] [central_server] %(message)s",
)
logger = logging.getLogger("central_server.run")
_TOKEN_QUERY_RE = re.compile(r"(token=)[^&\s\"']+", re.IGNORECASE)


class _RedactAccessTokenFilter(logging.Filter):
    """Enmascara el parámetro ?token= en logs de acceso Uvicorn (ej. WS /ws/operator)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _TOKEN_QUERY_RE.sub(r"\1***", record.msg)
        if record.args:
            record.args = tuple(
                _TOKEN_QUERY_RE.sub(r"\1***", arg) if isinstance(arg, str) else arg
                for arg in record.args
            )
        return True


def ensure_directories(storage_dir: str, models_dir: str) -> None:
    Path(storage_dir).mkdir(parents=True, exist_ok=True)
    Path(models_dir).mkdir(parents=True, exist_ok=True)
    logger.info("Directorios verificados (storage=%s, models=%s).", storage_dir, models_dir)


def wait_for_postgres(
    sync_db_url: str, max_attempts: int = 30, delay_sec: float = 2.0
) -> None:
    engine = create_engine(sync_db_url, pool_pre_ping=True)
    try:
        for attempt in range(1, max_attempts + 1):
            try:
                with engine.connect() as conn:
                    conn.execute(text("SELECT 1"))
                logger.info("PostgreSQL disponible (intento %d/%d).", attempt, max_attempts)
                return
            except (SQLAlchemyError, OSError) as exc:
                logger.warning(
                    "Esperando PostgreSQL (%d/%d): %s",
                    attempt,
                    max_attempts,
                    exc.__class__.__name__,
                )
                time.sleep(delay_sec)
        raise RuntimeError(
            "PostgreSQL no respondió a tiempo antes de iniciar central_server."
        )
    finally:
        engine.dispose()


def wait_for_redis(
    redis_url: str, max_attempts: int = 30, delay_sec: float = 1.5
) -> None:
    for attempt in range(1, max_attempts + 1):
        client = None
        try:
            client = redis.from_url(redis_url, socket_connect_timeout=2)
            if client.ping():
                logger.info("Redis disponible (intento %d/%d).", attempt, max_attempts)
                return
        except (RedisError, OSError) as exc:
            logger.warning(
                "Esperando Redis (%d/%d): %s",
                attempt,
                max_attempts,
                exc.__class__.__name__,
            )
            time.sleep(delay_sec)
        finally:
            if client is not None:
                client.close()
    raise RuntimeError("Redis no respondió a tiempo antes de iniciar central_server.")


def run_alembic_migrations() -> None:
    logger.info("Ejecutando migraciones pendientes con Alembic (alembic upgrade head)...")
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(BASE_DIR),
        check=True,
    )
    logger.info("Migraciones Alembic aplicadas correctamente.")


def verify_onnx_models(models_dir: str) -> None:
    expected = ("det_500m.onnx", "2.7_80x80_MiniFASNetV2.onnx", "w600k_mbf.onnx")
    missing = [name for name in expected if not (Path(models_dir) / name).exists()]
    if missing:
        logger.info(
            "Modelos ONNX de Fase 2 aún pendientes en %s: %s",
            models_dir,
            ", ".join(missing),
        )
    else:
        logger.info("Todos los modelos ONNX biométricos verificados en %s.", models_dir)


def main() -> None:
    settings = get_settings()
    logger.info("=== Iniciando boot de central_server (FastAPI + Alembic + pgvector + Redis) ===")
    _ensure_safe_jwt_secret(settings)

    ensure_directories(settings.STORAGE_DIR, settings.MODELS_DIR)
    wait_for_postgres(settings.sync_database_url)
    wait_for_redis(settings.REDIS_URL)

    if settings.AUTO_MIGRATE:
        run_alembic_migrations()
    else:
        logger.info("AUTO_MIGRATE=false; omitiendo ejecución automática de Alembic.")

    seed_dev_data_sync(settings.sync_database_url, settings=settings)
    verify_onnx_models(settings.MODELS_DIR)

    logging.getLogger("uvicorn.access").addFilter(_RedactAccessTokenFilter())
    reload_enabled = (
        settings.APP_ENV == "development"
        and os.getenv("UVICORN_RELOAD", "false").lower() == "true"
    )
    logger.info(
        "Levantando Uvicorn en %s:%s (reload=%s)...",
        settings.HOST,
        settings.PORT,
        reload_enabled,
    )
    uvicorn.run(
        "app.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=reload_enabled,
    )


if __name__ == "__main__":
    main()

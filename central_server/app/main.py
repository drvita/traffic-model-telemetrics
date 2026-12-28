from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

import redis.asyncio as aioredis
from fastapi import FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.api.v1 import api_v1_router
from app.api.v1.ws import router as ws_router
from app.core.config import get_settings
from app.core.database import engine
from app.core.security import _ensure_safe_jwt_secret
from app.mcp.router import router as mcp_router
from app.services.redis_queue import broker
from app.workers.face_pipeline import PHASE2_MODEL_FILES
from app.workers.worker_pool import RedisWorkerPool

settings = get_settings()
PHASE2_MODEL_MAP: dict[str, str] = PHASE2_MODEL_FILES


def _inspect_models(models_dir: str) -> dict[str, bool]:
    base = Path(models_dir)
    return {
        capability: (base / filename).is_file()
        for capability, filename in PHASE2_MODEL_MAP.items()
    }


@asynccontextmanager
async def lifespan(_app: FastAPI):
    cfg = get_settings()
    _ensure_safe_jwt_secret(cfg)
    worker_pool: RedisWorkerPool | None = None
    if (
        os.getenv("DISABLE_WORKERS", "false").lower() != "true"
        and cfg.APP_ENV.lower() != "test"
    ):
        await broker.start_pubsub_listener()
        worker_pool = RedisWorkerPool(settings=cfg, broker=broker)
        await worker_pool.start()
    try:
        yield
    finally:
        if worker_pool is not None:
            await worker_pool.stop()
        await broker.close()


app = FastAPI(
    title=settings.APP_NAME,
    version="0.2.0",
    description="API Central HITL, Orquestación Redis y Pipeline Biométrico ONNX + pgvector",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_v1_router)
app.include_router(ws_router)
app.include_router(mcp_router)


@app.get("/health", tags=["system"])
@app.get("/api/health", tags=["system"])
async def health_check() -> JSONResponse:
    """Expone únicamente banderas booleanas de salud operativa sin filtrar detalles internos."""
    cfg = get_settings()
    db_ok = False
    pgvector_ok = False
    migrations_ok = False
    redis_ok = False

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
            db_ok = True
            ext = await conn.execute(
                text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
            )
            pgvector_ok = ext.scalar_one_or_none() == 1
            try:
                rev_res = await conn.execute(
                    text("SELECT version_num FROM alembic_version LIMIT 1")
                )
                migrations_ok = bool(rev_res.scalar_one_or_none())
            except SQLAlchemyError:
                migrations_ok = False
    except (SQLAlchemyError, OSError):
        db_ok = False

    redis_client = None
    try:
        redis_client = aioredis.from_url(cfg.REDIS_URL, socket_connect_timeout=2)
        redis_ok = bool(await redis_client.ping())
    except (RedisError, OSError, TimeoutError):
        redis_ok = False
    finally:
        if redis_client is not None:
            await redis_client.aclose()

    storage_path = Path(cfg.STORAGE_DIR)
    storage_ok = storage_path.exists() and os.access(storage_path, os.W_OK)

    services = {
        "database": db_ok,
        "vector_store": pgvector_ok,
        "migrations": migrations_ok,
        "cache_queue": redis_ok,
        "storage": storage_ok,
    }
    models = _inspect_models(cfg.MODELS_DIR)
    try:
        _ensure_safe_jwt_secret(cfg)
        jwt_safe = bool(cfg.JWT_SECRET_KEY)
    except RuntimeError:
        jwt_safe = False

    critical_env = {
        "database_url": bool(cfg.DATABASE_URL),
        "redis_url": bool(cfg.REDIS_URL),
        "jwt_secret": jwt_safe,
    }

    healthy = all(services.values()) and all(critical_env.values())
    http_code = (
        status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE
    )
    return JSONResponse(
        status_code=http_code,
        content={
            "status": healthy,
            "services": services,
            "models": models,
            "critical_env": critical_env,
        },
    )

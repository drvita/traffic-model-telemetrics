from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.security import hash_api_key, hash_password
from app.models.entities import Camera, Client, EdgeDevice, Operator

logger = logging.getLogger("central_server.services.dev_seed")


class _SyncSessionAsyncAdapter:
    """Adapta una sesión síncrona SQLAlchemy a la interfaz usada por seed_dev_data_async."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, instance: Any) -> None:
        self._session.add(instance)

    async def execute(self, statement: Any) -> Any:
        return self._session.execute(statement)

    async def flush(self) -> None:
        self._session.flush()

    async def commit(self) -> None:
        self._session.commit()


async def seed_dev_data_async(
    db: AsyncSession | _SyncSessionAsyncAdapter,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Carga datos iniciales de prueba idempotentes SOLO fuera de producción."""
    cfg = settings or get_settings()
    if cfg.is_production or not cfg.should_seed_dev_data:
        return {
            "seeded": False,
            "reason": "production_or_disabled",
            "app_env": cfg.APP_ENV,
        }

    client_res = await db.execute(select(Client).where(Client.code == cfg.SEED_CLIENT_CODE))
    client = client_res.scalar_one_or_none()
    client_created = False
    if client is None:
        client = Client(
            code=cfg.SEED_CLIENT_CODE,
            name=cfg.SEED_CLIENT_NAME,
            address="Entorno local de pruebas",
            timezone="America/Mexico_City",
            is_active=True,
        )
        db.add(client)
        await db.flush()
        client_created = True

    devices_created: list[str] = []
    cameras_created = 0
    channels = cfg.seed_camera_channel_list or [1]

    for device_uid in cfg.seed_device_id_list:
        dev_res = await db.execute(select(EdgeDevice).where(EdgeDevice.device_uid == device_uid))
        device = dev_res.scalar_one_or_none()
        if device is None:
            device = EdgeDevice(
                client_id=client.id,
                device_uid=device_uid,
                api_key_hash=hash_api_key(cfg.SEED_EDGE_API_KEY),
                hostname_lan="localhost",
                status="OFFLINE",
            )
            db.add(device)
            await db.flush()
            devices_created.append(device_uid)

        for channel in channels:
            cam_res = await db.execute(
                select(Camera).where(
                    Camera.edge_device_id == device.id,
                    Camera.channel_number == channel,
                )
            )
            camera = cam_res.scalar_one_or_none()
            if camera is None:
                db.add(
                    Camera(
                        client_id=client.id,
                        edge_device_id=device.id,
                        channel_number=channel,
                        name=f"Cámara #{channel} ({device_uid})",
                        zone_label=f"Canal {channel}",
                        is_active=True,
                    )
                )
                cameras_created += 1

    normalized_email = cfg.SEED_OPERATOR_EMAIL.strip().lower()
    op_res = await db.execute(select(Operator).where(Operator.email == normalized_email))
    operator = op_res.scalar_one_or_none()
    operator_created = False
    if operator is None:
        db.add(
            Operator(
                email=normalized_email,
                full_name=cfg.SEED_OPERATOR_NAME,
                password_hash=hash_password(cfg.SEED_OPERATOR_PASSWORD),
                role="ADMIN",
                is_active=True,
            )
        )
        operator_created = True

    await db.commit()
    logger.info(
        "Seed de desarrollo verificado (client=%s, nuevos_devices=%s, nuevas_camaras=%d, nuevo_admin=%s).",
        client.code,
        devices_created,
        cameras_created,
        operator_created,
    )
    return {
        "seeded": True,
        "client_code": client.code,
        "client_created": client_created,
        "devices_created": devices_created,
        "cameras_created": cameras_created,
        "operator_created": operator_created,
    }


def seed_dev_data_sync(
    sync_db_url: str,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Ejecuta el seed de desarrollo usando conexión síncrona de arranque (run.py)."""
    cfg = settings or get_settings()
    if cfg.is_production or not cfg.should_seed_dev_data:
        logger.info(
            "Seed de desarrollo deshabilitado (APP_ENV=%s, SEED_DEV_DATA=%s).",
            cfg.APP_ENV,
            cfg.SEED_DEV_DATA,
        )
        return {
            "seeded": False,
            "reason": "production_or_disabled",
            "app_env": cfg.APP_ENV,
        }

    engine = create_engine(sync_db_url, pool_pre_ping=True)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with session_factory() as session:
            adapter = _SyncSessionAsyncAdapter(session)
            return asyncio.run(seed_dev_data_async(adapter, settings=cfg))
    finally:
        engine.dispose()

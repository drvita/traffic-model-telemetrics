from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

CENTRAL_DIR = Path(__file__).resolve().parents[1]
if str(CENTRAL_DIR) not in sys.path:
    sys.path.insert(0, str(CENTRAL_DIR))

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("DISABLE_WORKERS", "true")

import app.models  # noqa: E402, F401
from app.core.config import get_settings  # noqa: E402
from app.core.database import Base, get_db  # noqa: E402
from app.services.dev_seed import seed_dev_data_async  # noqa: E402
from app.services.redis_queue import broker  # noqa: E402


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(_type: Any, _compiler: Any, **_kw: Any) -> str:
    return "JSON"


@compiles(Vector, "sqlite")
def _compile_vector_sqlite(_type: Any, _compiler: Any, **_kw: Any) -> str:
    return "TEXT"


class AsyncSessionAdapter:
    """Adapta una sesión síncrona SQLite en pruebas a la interfaz AsyncSession usada por FastAPI."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self.bind = session.get_bind()

    def add(self, instance: Any) -> None:
        self._session.add(instance)

    def add_all(self, instances: list[Any]) -> None:
        self._session.add_all(instances)

    async def delete(self, instance: Any) -> None:
        self._session.delete(instance)

    async def execute(self, statement: Any) -> Any:
        return self._session.execute(statement)

    async def scalar(self, statement: Any) -> Any:
        return self._session.scalar(statement)

    async def scalars(self, statement: Any) -> Any:
        return self._session.scalars(statement)

    async def get(self, entity: Any, ident: Any, **kwargs: Any) -> Any:
        return self._session.get(entity, ident, **kwargs)

    async def flush(self) -> None:
        self._session.flush()

    async def commit(self) -> None:
        self._session.commit()

    async def rollback(self) -> None:
        self._session.rollback()

    async def refresh(self, instance: Any) -> None:
        self._session.refresh(instance)

    async def close(self) -> None:
        self._session.close()


@pytest.fixture()
def test_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    storage_dir = tmp_path / "storage" / "events"
    models_dir = tmp_path / "models"
    storage_dir.mkdir(parents=True, exist_ok=True)
    models_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DISABLE_WORKERS", "true")
    monkeypatch.setenv("STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MODELS_DIR", str(models_dir))
    monkeypatch.setenv("JWT_SECRET_KEY", "test-only-super-secret-jwt-key-123456")
    monkeypatch.setenv("SEED_DEV_DATA", "true")
    get_settings.cache_clear()

    broker._force_in_memory = True
    broker._mem_queue.clear()
    broker._mem_published.clear()
    broker._mem_live_commands.clear()
    broker._mem_live_frames.clear()
    broker._pubsub_listener_active = False

    yield tmp_path

    get_settings.cache_clear()


@pytest.fixture()
def session_factory(test_env: Path):
    db_file = test_env / "test_central.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.fixture()
def db_session(session_factory) -> AsyncSessionAdapter:
    session = session_factory()
    adapter = AsyncSessionAdapter(session)
    try:
        yield adapter
    finally:
        session.close()


@pytest.fixture()
def client(session_factory, test_env: Path) -> TestClient:
    from app.main import app

    seed_session = session_factory()
    try:
        asyncio.run(seed_dev_data_async(AsyncSessionAdapter(seed_session), settings=get_settings()))
    finally:
        seed_session.close()

    async def _override_get_db() -> AsyncGenerator[AsyncSessionAdapter, None]:
        raw_session = session_factory()
        adapter = AsyncSessionAdapter(raw_session)
        try:
            yield adapter
        finally:
            raw_session.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


@pytest.fixture()
def operator_headers(client: TestClient) -> dict[str, str]:
    settings = get_settings()
    resp = client.post(
        "/api/v1/auth/login",
        json={
            "email": settings.SEED_OPERATOR_EMAIL,
            "password": settings.SEED_OPERATOR_PASSWORD,
        },
    )
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def device_headers() -> dict[str, str]:
    settings = get_settings()
    return {
        "X-Device-Id": "dev-mac-webcam-001",
        "X-Api-Key": settings.SEED_EDGE_API_KEY,
    }


@pytest.fixture()
def valid_jpeg_bytes() -> bytes:
    img = np.zeros((64, 64, 3), dtype=np.uint8)
    img[10:50, 20:45] = (0, 200, 120)
    ok, encoded = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    assert ok
    return encoded.tobytes()

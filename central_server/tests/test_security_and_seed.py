from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.security import (
    create_access_token,
    decode_access_token,
    hash_api_key,
    hash_password,
    verify_api_key,
    verify_password,
)
from app.models.entities import Camera, Client, EdgeDevice, Operator
from app.services.dev_seed import seed_dev_data_async, seed_dev_data_sync


def test_password_and_api_key_hashing() -> None:
    hashed_pw = hash_password("SecurePass123!")
    assert verify_password("SecurePass123!", hashed_pw) is True
    assert verify_password("WrongPass", hashed_pw) is False
    assert verify_password("x" * 80, hashed_pw) is False

    raw_key = "rc_edge_test_key_001"
    hashed_key = hash_api_key(raw_key)
    assert hashed_key.startswith("pbkdf2_sha256$")
    assert verify_api_key(raw_key, hashed_key) is True
    assert verify_api_key("wrong-key", hashed_key) is False


def test_jwt_production_secret_guard() -> None:
    dev_cfg = Settings(APP_ENV="development", JWT_SECRET_KEY="dev_change_this_secret_key")
    token, expires_in = create_access_token("op-1", "ADMIN", settings=dev_cfg)
    assert expires_in > 0
    decoded = decode_access_token(token, settings=dev_cfg)
    assert decoded["sub"] == "op-1"
    assert decoded["role"] == "ADMIN"

    prod_bad_cfg = Settings(APP_ENV="production", JWT_SECRET_KEY="dev_change_this_secret_key")
    with pytest.raises(RuntimeError):
        create_access_token("op-1", "ADMIN", settings=prod_bad_cfg)

    prod_short_cfg = Settings(APP_ENV="production", JWT_SECRET_KEY="too-short-secret-1234567890")
    with pytest.raises(RuntimeError):
        create_access_token("op-1", "ADMIN", settings=prod_short_cfg)

    prod_ok_cfg = Settings(
        APP_ENV="production",
        JWT_SECRET_KEY="real-prod-secret-9876543210-minimum-32-bytes",
    )
    prod_token, _ = create_access_token("op-2", "OPERATOR", settings=prod_ok_cfg)
    assert decode_access_token(prod_token, settings=prod_ok_cfg)["sub"] == "op-2"


def test_seed_dev_data_runs_in_development_and_is_idempotent(db_session) -> None:
    dev_cfg = Settings(APP_ENV="development", SEED_DEV_DATA=True)
    first = asyncio.run(seed_dev_data_async(db_session, settings=dev_cfg))
    assert first["seeded"] is True
    assert first["client_created"] is True
    assert set(first["devices_created"]) == {"dev-mac-webcam-001", "rpi5-cliente-001"}
    assert first["cameras_created"] == 8  # 2 devices x 4 channels (1, 4, 6, 7)
    assert first["operator_created"] is True

    second = asyncio.run(seed_dev_data_async(db_session, settings=dev_cfg))
    assert second["seeded"] is True
    assert second["client_created"] is False
    assert second["devices_created"] == []
    assert second["cameras_created"] == 0
    assert second["operator_created"] is False

    client_count = asyncio.run(db_session.scalar(select(func.count(Client.id))))
    dev_count = asyncio.run(db_session.scalar(select(func.count(EdgeDevice.id))))
    cam_count = asyncio.run(db_session.scalar(select(func.count(Camera.id))))
    op_count = asyncio.run(db_session.scalar(select(func.count(Operator.id))))
    assert (client_count, dev_count, cam_count, op_count) == (1, 2, 8, 1)


def test_seed_dev_data_blocked_in_production_and_disabled_modes(db_session, tmp_path) -> None:
    for env_name in ("production", "PRODUCTION", "staging", "prod"):
        cfg = Settings(APP_ENV=env_name, SEED_DEV_DATA=True)
        res = asyncio.run(seed_dev_data_async(db_session, settings=cfg))
        assert res["seeded"] is False
        assert res["reason"] == "production_or_disabled"

        sync_res = seed_dev_data_sync(f"sqlite:///{tmp_path / 'unused.db'}", settings=cfg)
        assert sync_res["seeded"] is False

    disabled_cfg = Settings(APP_ENV="development", SEED_DEV_DATA=False)
    res_disabled = asyncio.run(seed_dev_data_async(db_session, settings=disabled_cfg))
    assert res_disabled["seeded"] is False

    assert asyncio.run(db_session.scalar(select(func.count(Client.id)))) == 0
    assert asyncio.run(db_session.scalar(select(func.count(EdgeDevice.id)))) == 0
    assert asyncio.run(db_session.scalar(select(func.count(Operator.id)))) == 0


def test_operator_login_and_role_guards(client, operator_headers, session_factory) -> None:
    me_resp = client.get("/api/v1/auth/me", headers=operator_headers)
    assert me_resp.status_code == 200
    assert me_resp.json()["email"] == "admin@reccam.local"
    assert me_resp.json()["role"] == "ADMIN"

    bad_login = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@reccam.local", "password": "IncorrectPassword"},
    )
    assert bad_login.status_code == 401

    # Crear operador con rol OPERATOR (no ADMIN) para validar RBAC
    with session_factory() as s:
        op = Operator(
            email="op@reccam.local",
            full_name="Operador Turno",
            password_hash=hash_password("OpPass123!"),
            role="OPERATOR",
            is_active=True,
        )
        s.add(op)
        s.commit()

    op_login = client.post(
        "/api/v1/auth/login",
        json={"email": "op@reccam.local", "password": "OpPass123!"},
    )
    assert op_login.status_code == 200
    op_token = op_login.json()["access_token"]

    denied = client.post(
        "/api/v1/clients",
        headers={"Authorization": f"Bearer {op_token}"},
        json={"code": "CLI-NOPE", "name": "No permitido"},
    )
    assert denied.status_code == 403

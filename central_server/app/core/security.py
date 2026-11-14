from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import bcrypt
import jwt
from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.models.entities import Client, EdgeDevice, Operator

_PBKDF2_ITERATIONS = 100_000
_MIN_PROD_JWT_BYTES = 32
_INSECURE_JWT_SECRETS = {
    "dev_change_this_secret_key",
    "cambiar_por_secreto_largo_aleatorio",
    "changeme",
    "secret",
}
bearer_scheme = HTTPBearer(auto_error=False)


def _ensure_safe_jwt_secret(settings: Settings) -> None:
    if not settings.is_production:
        return
    secret = settings.JWT_SECRET_KEY.strip()
    if (
        not secret
        or secret in _INSECURE_JWT_SECRETS
        or len(secret.encode("utf-8")) < _MIN_PROD_JWT_BYTES
    ):
        raise RuntimeError(
            "JWT_SECRET_KEY inseguro o menor a 32 bytes no permitido en producción."
        )


def hash_password(password: str) -> str:
    """Genera hash bcrypt seguro validando límites de entrada."""
    if not password:
        raise ValueError("La contraseña no puede estar vacía.")
    raw = password.encode("utf-8")
    if len(raw) > 72:
        raise ValueError("La contraseña excede el límite de 72 bytes para bcrypt.")
    return bcrypt.hashpw(raw, bcrypt.gensalt()).decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verifica contraseña en texto plano contra su hash bcrypt."""
    if not plain_password or not password_hash:
        return False
    raw = plain_password.encode("utf-8")
    if len(raw) > 72:
        return False
    try:
        return bcrypt.checkpw(raw, password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def generate_raw_api_key(prefix: str = "rc_edge") -> str:
    """Genera una API key aleatoria de alta entropía para nuevos nodos edge_client."""
    return f"{prefix}_{secrets.token_urlsafe(32)}"


def hash_api_key(api_key: str) -> str:
    """Hashea API key con PBKDF2-HMAC-SHA256 y salt aleatorio."""
    if not api_key:
        raise ValueError("La API key no puede estar vacía.")
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", api_key.encode("utf-8"), salt, _PBKDF2_ITERATIONS
    )
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_api_key(plain_api_key: str, api_key_hash: str) -> bool:
    """Verifica API key en tiempo constante contra PBKDF2-SHA256 o bcrypt legado."""
    if not plain_api_key or not api_key_hash:
        return False
    if api_key_hash.startswith("pbkdf2_sha256$"):
        parts = api_key_hash.split("$")
        if len(parts) != 4:
            return False
        try:
            iterations = int(parts[1])
            salt = bytes.fromhex(parts[2])
            expected_hex = parts[3]
        except ValueError:
            return False
        derived = hashlib.pbkdf2_hmac(
            "sha256", plain_api_key.encode("utf-8"), salt, iterations
        ).hex()
        return hmac.compare_digest(derived, expected_hex)
    if api_key_hash.startswith(("$2a$", "$2b$", "$2y$")):
        return verify_password(plain_api_key, api_key_hash)
    return False


_DUMMY_API_KEY_HASH = hash_api_key("dummy-constant-time-api-key-placeholder")


def create_access_token(
    subject: str,
    role: str,
    expires_minutes: int | None = None,
    settings: Settings | None = None,
) -> tuple[str, int]:
    """Emite JWT firmado HS256 con expiración explícita."""
    cfg = settings or get_settings()
    _ensure_safe_jwt_secret(cfg)
    ttl_minutes = int(expires_minutes or cfg.ACCESS_TOKEN_EXPIRE_MINUTES)
    now = datetime.now(UTC)
    exp = now + timedelta(minutes=ttl_minutes)
    payload = {
        "sub": str(subject),
        "role": str(role),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    token = jwt.encode(payload, cfg.JWT_SECRET_KEY, algorithm=cfg.JWT_ALGORITHM)
    return token, ttl_minutes * 60


def decode_access_token(
    token: str, settings: Settings | None = None
) -> dict[str, Any]:
    """Decodifica y valida firma y expiración de un token JWT."""
    cfg = settings or get_settings()
    _ensure_safe_jwt_secret(cfg)
    return jwt.decode(token, cfg.JWT_SECRET_KEY, algorithms=[cfg.JWT_ALGORITHM])


async def get_operator_from_token(
    token: str,
    db: AsyncSession,
    settings: Settings | None = None,
) -> Operator | None:
    """Resuelve un operador activo desde un JWT válido; retorna None si falla."""
    try:
        payload = decode_access_token(token, settings=settings)
        operator_id = uuid.UUID(str(payload.get("sub", "")))
    except (jwt.PyJWTError, ValueError, TypeError, RuntimeError):
        return None
    operator = await db.get(Operator, operator_id)
    if operator is None or not operator.is_active:
        return None
    return operator


async def get_current_operator(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Operator:
    """Dependencia FastAPI que exige Bearer JWT válido de un operador activo."""
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token de autenticación requerido.",
        )
    operator = await get_operator_from_token(credentials.credentials, db)
    if operator is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token inválido, expirado o operador inactivo.",
        )
    return operator


def require_roles(*allowed_roles: str):
    """Dependencia de autorización por rol de operador (OPERATOR, SUPERVISOR, ADMIN)."""

    async def _role_guard(
        operator: Annotated[Operator, Depends(get_current_operator)],
    ) -> Operator:
        if operator.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Permisos insuficientes para esta operación.",
            )
        return operator

    return _role_guard


async def get_authenticated_device(
    db: Annotated[AsyncSession, Depends(get_db)],
    x_device_id: Annotated[str | None, Header(alias="X-Device-Id")] = None,
    x_api_key: Annotated[str | None, Header(alias="X-Api-Key")] = None,
) -> EdgeDevice:
    """Autentica nodos edge_client por X-Device-Id + X-Api-Key en tiempo constante."""
    if not x_device_id or not x_api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Cabeceras X-Device-Id y X-Api-Key requeridas.",
        )

    stmt = select(EdgeDevice).where(EdgeDevice.device_uid == x_device_id.strip())
    result = await db.execute(stmt)
    device = result.scalar_one_or_none()

    if device is None:
        verify_api_key(x_api_key, _DUMMY_API_KEY_HASH)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Credenciales de dispositivo inválidas.",
        )

    key_valid = verify_api_key(x_api_key, device.api_key_hash)
    client = await db.get(Client, device.client_id)
    if not key_valid or client is None or not client.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Credenciales de dispositivo inválidas.",
        )
    return device


def assert_device_matches(device: EdgeDevice, claimed_device_id: str) -> None:
    """Evita suplantación verificando en bytes UTF-8 que device_id coincida con X-Device-Id."""
    expected = str(device.device_uid).encode("utf-8")
    claimed = str(claimed_device_id).strip().encode("utf-8")
    if not hmac.compare_digest(expected, claimed):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="El device_id declarado no coincide con el dispositivo autenticado.",
        )

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import (
    create_access_token,
    get_current_operator,
    hash_password,
    verify_password,
)
from app.models.entities import Operator
from app.schemas.api_schemas import LoginRequest, OperatorOut, TokenResponse

router = APIRouter(prefix="/auth", tags=["auth"])

_DUMMY_PASSWORD_HASH = hash_password("dummy-constant-time-password-check")


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TokenResponse:
    stmt = select(Operator).where(Operator.email == body.email)
    operator = (await db.execute(stmt)).scalar_one_or_none()

    if operator is None:
        verify_password(body.password, _DUMMY_PASSWORD_HASH)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Credenciales inválidas.",
        )

    if (
        not verify_password(body.password, operator.password_hash)
        or not operator.is_active
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Credenciales inválidas o cuenta inactiva.",
        )

    operator.last_login_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(operator)

    token, expires_in = create_access_token(
        subject=str(operator.id), role=operator.role
    )
    return TokenResponse(
        access_token=token,
        expires_in=expires_in,
        operator=OperatorOut.model_validate(operator),
    )


@router.get("/me", response_model=OperatorOut)
async def get_me(
    operator: Annotated[Operator, Depends(get_current_operator)],
) -> OperatorOut:
    return OperatorOut.model_validate(operator)

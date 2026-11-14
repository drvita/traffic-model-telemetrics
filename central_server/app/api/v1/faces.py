from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import get_current_operator, require_roles
from app.models.entities import Client, FaceIdentity, Operator
from app.schemas.api_schemas import FaceIdentityCreateRequest, FaceIdentityOut

router = APIRouter(prefix="/faces", tags=["faces"])


@router.get("", response_model=list[FaceIdentityOut])
async def list_face_identities(
    _: Annotated[Operator, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    client_id: Annotated[uuid.UUID | None, Query()] = None,
    category: Annotated[str | None, Query()] = None,
) -> list[FaceIdentityOut]:
    if category == "TRUSTED" and client_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Se requiere client_id para consultar identidades TRUSTED.",
        )

    stmt = select(FaceIdentity).where(FaceIdentity.is_active.is_(True))
    if client_id is not None:
        stmt = stmt.where(FaceIdentity.client_id == client_id)
    else:
        # Sin client_id explícito nunca se exponen rostros TRUSTED entre tenants
        stmt = stmt.where(FaceIdentity.category != "TRUSTED")

    if category is not None:
        stmt = stmt.where(FaceIdentity.category == category)

    rows = (
        await db.execute(stmt.order_by(FaceIdentity.created_at.desc()))
    ).scalars().all()
    return [FaceIdentityOut.model_validate(item) for item in rows]


@router.post("", response_model=FaceIdentityOut, status_code=status.HTTP_201_CREATED)
async def create_face_identity(
    body: FaceIdentityCreateRequest,
    operator: Annotated[Operator, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> FaceIdentityOut:
    if body.client_id is not None:
        client = await db.get(Client, body.client_id)
        if client is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Cliente no encontrado."
            )

    identity = FaceIdentity(
        client_id=body.client_id,
        category=body.category,
        display_name=body.display_name,
        embedding=body.embedding,
        created_by_operator_id=operator.id,
        notes=body.notes,
        is_active=True,
    )
    db.add(identity)
    await db.commit()
    await db.refresh(identity)
    return FaceIdentityOut.model_validate(identity)


@router.delete("/{identity_id}", status_code=status.HTTP_204_NO_CONTENT)
async def deactivate_face_identity(
    identity_id: uuid.UUID,
    _: Annotated[Operator, Depends(require_roles("ADMIN", "SUPERVISOR"))],
    db: Annotated[AsyncSession, Depends(get_db)],
    client_id: Annotated[uuid.UUID | None, Query()] = None,
) -> Response:
    identity = await db.get(FaceIdentity, identity_id)
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Identidad no encontrada."
        )
    if client_id is not None and identity.client_id != client_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="La identidad no pertenece al cliente especificado.",
        )
    identity.is_active = False
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)

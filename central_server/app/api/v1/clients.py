from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import (
    generate_raw_api_key,
    get_current_operator,
    hash_api_key,
    require_roles,
)
from app.models.entities import Camera, Client, EdgeDevice, Operator
from app.schemas.api_schemas import (
    CameraCreateRequest,
    CameraOut,
    ClientCreateRequest,
    ClientOut,
    EdgeDeviceCreatedOut,
    EdgeDeviceCreateRequest,
    EdgeDeviceOut,
)

router = APIRouter(prefix="/clients", tags=["clients"])


@router.get("", response_model=list[ClientOut])
async def list_clients(
    _: Annotated[Operator, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[ClientOut]:
    rows = (
        await db.execute(select(Client).order_by(Client.created_at.desc()))
    ).scalars().all()
    return [ClientOut.model_validate(item) for item in rows]


@router.post("", response_model=ClientOut, status_code=status.HTTP_201_CREATED)
async def create_client(
    body: ClientCreateRequest,
    _: Annotated[Operator, Depends(require_roles("ADMIN", "SUPERVISOR"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ClientOut:
    existing = (
        await db.execute(select(Client).where(Client.code == body.code))
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ya existe un cliente con ese código.",
        )

    client = Client(
        code=body.code,
        name=body.name,
        address=body.address,
        contact_phone=body.contact_phone,
        timezone=body.timezone,
        is_active=True,
    )
    db.add(client)
    await db.commit()
    await db.refresh(client)
    return ClientOut.model_validate(client)


@router.get("/{client_id}/devices", response_model=list[EdgeDeviceOut])
async def list_client_devices(
    client_id: uuid.UUID,
    _: Annotated[Operator, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[EdgeDeviceOut]:
    client = await db.get(Client, client_id)
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Cliente no encontrado."
        )
    rows = (
        await db.execute(select(EdgeDevice).where(EdgeDevice.client_id == client_id))
    ).scalars().all()
    return [EdgeDeviceOut.model_validate(item) for item in rows]


@router.post(
    "/{client_id}/devices",
    response_model=EdgeDeviceCreatedOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_client_device(
    client_id: uuid.UUID,
    body: EdgeDeviceCreateRequest,
    _: Annotated[Operator, Depends(require_roles("ADMIN", "SUPERVISOR"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> EdgeDeviceCreatedOut:
    client = await db.get(Client, client_id)
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Cliente no encontrado."
        )

    existing = (
        await db.execute(
            select(EdgeDevice).where(EdgeDevice.device_uid == body.device_uid)
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="El device_uid ya está registrado.",
        )

    raw_api_key = generate_raw_api_key()
    device = EdgeDevice(
        client_id=client.id,
        device_uid=body.device_uid,
        api_key_hash=hash_api_key(raw_api_key),
        hostname_lan=body.hostname_lan,
        firmware_version=body.firmware_version,
        status="OFFLINE",
    )
    db.add(device)
    await db.commit()
    await db.refresh(device)

    out = EdgeDeviceOut.model_validate(device)
    return EdgeDeviceCreatedOut(**out.model_dump(), api_key=raw_api_key)


@router.get("/{client_id}/cameras", response_model=list[CameraOut])
async def list_client_cameras(
    client_id: uuid.UUID,
    _: Annotated[Operator, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[CameraOut]:
    client = await db.get(Client, client_id)
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Cliente no encontrado."
        )
    rows = (
        await db.execute(
            select(Camera)
            .where(Camera.client_id == client_id)
            .order_by(Camera.channel_number.asc())
        )
    ).scalars().all()
    return [CameraOut.model_validate(item) for item in rows]


@router.post(
    "/{client_id}/cameras",
    response_model=CameraOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_client_camera(
    client_id: uuid.UUID,
    body: CameraCreateRequest,
    _: Annotated[Operator, Depends(require_roles("ADMIN", "SUPERVISOR"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> CameraOut:
    client = await db.get(Client, client_id)
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Cliente no encontrado."
        )

    device = await db.get(EdgeDevice, body.edge_device_id)
    if device is None or device.client_id != client_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El dispositivo edge no pertenece al cliente indicado.",
        )

    existing = (
        await db.execute(
            select(Camera).where(
                Camera.edge_device_id == device.id,
                Camera.channel_number == body.channel_number,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="El canal ya está registrado para este dispositivo.",
        )

    camera = Camera(
        client_id=client.id,
        edge_device_id=device.id,
        channel_number=body.channel_number,
        name=body.name,
        zone_label=body.zone_label,
        is_active=True,
    )
    db.add(camera)
    await db.commit()
    await db.refresh(camera)
    return CameraOut.model_validate(camera)

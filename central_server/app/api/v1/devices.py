from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.security import (
    assert_device_matches,
    get_authenticated_device,
    get_current_operator,
)
from app.models.entities import EdgeDevice, Operator
from app.schemas.api_schemas import (
    HeartbeatRequest,
    HeartbeatResponse,
    LiveCommandResponse,
    LiveStartRequest,
)
from app.services.redis_queue import broker
from app.services.storage import InvalidFrameError, validate_jpeg_payload

router = APIRouter(prefix="/devices", tags=["devices"])


async def _get_device_or_404(db: AsyncSession, device_uid: str) -> EdgeDevice:
    stmt = select(EdgeDevice).where(EdgeDevice.device_uid == device_uid)
    device = (await db.execute(stmt)).scalar_one_or_none()
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Dispositivo edge no encontrado.",
        )
    return device


@router.post("/heartbeat", response_model=HeartbeatResponse)
async def device_heartbeat(
    body: HeartbeatRequest,
    device: Annotated[EdgeDevice, Depends(get_authenticated_device)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> HeartbeatResponse:
    assert_device_matches(device, body.device_id)
    now = datetime.now(UTC)
    device.status = "ONLINE"
    device.last_heartbeat_at = now
    device.telemetry_json = {
        "cpu_temp_c": body.cpu_temp_c,
        "cpu_percent": body.cpu_percent,
        "ram_percent": body.ram_percent,
        "cameras_online": body.cameras_online,
        "cameras_offline": body.cameras_offline,
    }
    await db.commit()
    return HeartbeatResponse(device_uid=device.device_uid, last_heartbeat_at=now)


@router.get("/{device_uid}/commands", response_model=LiveCommandResponse)
async def poll_device_commands(
    device_uid: str,
    device: Annotated[EdgeDevice, Depends(get_authenticated_device)],
) -> LiveCommandResponse:
    assert_device_matches(device, device_uid)
    cmd = await broker.pop_live_command(device.device_uid)
    if cmd is None:
        return LiveCommandResponse(action=None)
    return LiveCommandResponse(
        action=cmd.get("action"),
        camera_channel=cmd.get("camera_channel"),
        ttl_seconds=cmd.get("ttl_seconds"),
    )


@router.post("/{device_uid}/live-frame", status_code=status.HTTP_204_NO_CONTENT)
async def push_live_frame(
    device_uid: str,
    camera_channel: Annotated[int, Form(ge=1, le=64)],
    file: Annotated[UploadFile, File()],
    device: Annotated[EdgeDevice, Depends(get_authenticated_device)],
) -> Response:
    assert_device_matches(device, device_uid)
    settings = get_settings()
    data = await file.read(settings.MAX_FRAME_SIZE_BYTES + 1)
    try:
        validate_jpeg_payload(
            content_type=file.content_type,
            data=data,
            max_bytes=settings.MAX_FRAME_SIZE_BYTES,
        )
    except InvalidFrameError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    await broker.set_live_frame(device.device_uid, data, ttl_seconds=10)
    return Response(
        status_code=status.HTTP_204_NO_CONTENT,
        headers={"X-Camera-Channel": str(camera_channel)},
    )


@router.get("/{device_uid}/live-frame")
async def get_live_frame(
    device_uid: str,
    _: Annotated[Operator, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    await _get_device_or_404(db, device_uid)
    frame_bytes = await broker.get_live_frame(device_uid)
    if frame_bytes is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No hay frame en vivo disponible para este dispositivo.",
        )
    return Response(content=frame_bytes, media_type="image/jpeg")


@router.post("/{device_uid}/live/start", response_model=LiveCommandResponse)
async def start_live_stream(
    device_uid: str,
    body: LiveStartRequest,
    _: Annotated[Operator, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> LiveCommandResponse:
    device = await _get_device_or_404(db, device_uid)
    settings = get_settings()
    ttl = max(1.0, min(float(settings.LIVE_MAX_TTL_SECONDS), float(body.ttl_seconds)))
    cmd = await broker.set_live_command(
        device_uid=device.device_uid,
        action="START_LIVE",
        camera_channel=body.camera_channel,
        ttl_seconds=ttl,
    )
    await broker.publish_operator_event(
        "LIVE_STREAM_READY",
        {
            "device_uid": device.device_uid,
            "client_id": str(device.client_id),
            "camera_channel": body.camera_channel,
            "ttl_seconds": ttl,
            "frame_url": f"/api/v1/devices/{device.device_uid}/live-frame",
        },
    )
    return LiveCommandResponse(
        action=cmd["action"],
        camera_channel=cmd.get("camera_channel"),
        ttl_seconds=cmd.get("ttl_seconds"),
    )


@router.post("/{device_uid}/live/stop", response_model=LiveCommandResponse)
async def stop_live_stream(
    device_uid: str,
    _: Annotated[Operator, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> LiveCommandResponse:
    device = await _get_device_or_404(db, device_uid)
    await broker.clear_live_state(device.device_uid)
    cmd = await broker.set_live_command(device_uid=device.device_uid, action="STOP_LIVE")
    await broker.publish_operator_event(
        "LIVE_STREAM_CLOSED",
        {
            "device_uid": device.device_uid,
            "client_id": str(device.client_id),
        },
    )
    return LiveCommandResponse(action=cmd["action"])

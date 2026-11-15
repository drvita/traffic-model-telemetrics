from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.database import get_db
from app.core.security import (
    assert_device_matches,
    get_authenticated_device,
    get_current_operator,
)
from app.models.entities import (
    Camera,
    Client,
    EdgeDevice,
    Event,
    EventFrame,
    Operator,
    OperatorVerdict,
)
from app.schemas.api_schemas import (
    EventCreateRequest,
    EventCreateResponse,
    EventDetailOut,
    EventFrameOut,
    EventListResponse,
    EventSummaryOut,
    FrameUploadResponse,
    VerdictCreateRequest,
    VerdictOut,
)
from app.services.redis_queue import broker
from app.services.storage import (
    InvalidFrameError,
    resolve_frame_file_path,
    validate_and_save_frame_jpeg,
)
from app.workers.face_pipeline import BiometricONNXPipeline
from app.workers.threat_analyzer import evaluate_and_apply_event_decision

router = APIRouter(prefix="/events", tags=["events"])


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def _frame_url(event_id: uuid.UUID, sequence_number: int) -> str:
    return f"/api/v1/events/{event_id}/frames/{sequence_number}"


def _build_event_summary(
    event: Event,
    client_name: str | None,
    device_uid: str | None,
    camera: Camera | None,
    latest_verdict: str | None = None,
) -> EventSummaryOut:
    camera_label = None
    if camera is not None:
        camera_label = camera.zone_label or camera.name
    return EventSummaryOut(
        id=event.id,
        client_event_uuid=event.client_event_uuid,
        client_id=event.client_id,
        client_name=client_name,
        edge_device_id=event.edge_device_id,
        device_uid=device_uid,
        camera_channel=event.camera_channel,
        camera_label=camera_label,
        status=event.status,
        outcome=event.outcome,
        priority=event.priority,
        yolo_confidence=event.yolo_confidence,
        frames_received=event.frames_received,
        person_still_present=event.person_still_present,
        matched_identity_id=event.matched_identity_id,
        face_similarity=event.face_similarity,
        threat_tags=event.threat_tags_json,
        latest_verdict=latest_verdict,
        detected_at=event.detected_at,
        received_at=event.received_at,
        closed_at=event.closed_at,
    )


@router.post("", response_model=EventCreateResponse, status_code=status.HTTP_201_CREATED)
async def create_event(
    body: EventCreateRequest,
    response: Response,
    device: Annotated[EdgeDevice, Depends(get_authenticated_device)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> EventCreateResponse:
    assert_device_matches(device, body.device_id)

    existing_stmt = select(Event).where(
        Event.client_event_uuid == body.client_event_uuid
    )
    existing = (await db.execute(existing_stmt)).scalar_one_or_none()
    if existing is not None:
        if existing.edge_device_id != device.id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="El client_event_uuid ya fue registrado por otro dispositivo.",
            )
        response.status_code = status.HTTP_200_OK
        return EventCreateResponse(
            event_id=existing.id,
            id=existing.id,
            client_event_uuid=existing.client_event_uuid,
            status=existing.status,
            priority=existing.priority,
            duplicate=True,
        )

    cam_stmt = select(Camera).where(
        Camera.edge_device_id == device.id,
        Camera.channel_number == body.camera_channel,
    )
    camera = (await db.execute(cam_stmt)).scalar_one_or_none()
    client = await db.get(Client, device.client_id)

    event = Event(
        client_event_uuid=body.client_event_uuid,
        client_id=device.client_id,
        edge_device_id=device.id,
        camera_id=camera.id if camera else None,
        camera_channel=body.camera_channel,
        status="RECEIVING_FRAMES",
        outcome="PENDING",
        priority="MEDIUM",
        yolo_confidence=float(body.confidence),
        initial_bbox_json=list(body.bbox),
        detected_at=_ensure_utc(body.detected_at),
    )
    db.add(event)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raced = (await db.execute(existing_stmt)).scalar_one_or_none()
        if raced is not None and raced.edge_device_id == device.id:
            response.status_code = status.HTTP_200_OK
            return EventCreateResponse(
                event_id=raced.id,
                id=raced.id,
                client_event_uuid=raced.client_event_uuid,
                status=raced.status,
                priority=raced.priority,
                duplicate=True,
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflicto de identificador de evento.",
        ) from exc

    await db.refresh(event)

    camera_label = (
        (camera.zone_label or camera.name)
        if camera
        else f"Canal {event.camera_channel}"
    )
    await broker.publish_operator_event(
        "EVENT_CREATED",
        {
            "event_id": str(event.id),
            "client_id": str(event.client_id),
            "client_name": client.name if client else None,
            "camera_channel": event.camera_channel,
            "camera_label": camera_label,
            "status": event.status,
            "priority": event.priority,
            "detected_at": _ensure_utc(event.detected_at).isoformat(),
        },
    )

    return EventCreateResponse(
        event_id=event.id,
        id=event.id,
        client_event_uuid=event.client_event_uuid,
        status=event.status,
        priority=event.priority,
        duplicate=False,
    )


@router.post(
    "/{event_id}/frames",
    response_model=FrameUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_event_frame(
    event_id: uuid.UUID,
    response: Response,
    file: Annotated[UploadFile, File()],
    sequence_number: Annotated[int, Form(ge=1, le=120)],
    captured_at: Annotated[datetime, Form()],
    device: Annotated[EdgeDevice, Depends(get_authenticated_device)],
    db: Annotated[AsyncSession, Depends(get_db)],
    person_present: Annotated[bool, Form()] = True,
    is_first: Annotated[bool | None, Form()] = None,
    is_final: Annotated[bool, Form()] = False,
) -> FrameUploadResponse:
    settings = get_settings()
    if sequence_number > settings.MAX_EVENT_FRAMES:
        raise HTTPException(
            status_code=422,
            detail=f"sequence_number excede el límite configurado ({settings.MAX_EVENT_FRAMES}).",
        )

    bind = getattr(db, "bind", None)
    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
    ev_stmt = select(Event).where(Event.id == event_id)
    if dialect_name == "postgresql":
        ev_stmt = ev_stmt.with_for_update()
    event = (await db.execute(ev_stmt)).scalar_one_or_none()
    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Evento no encontrado."
        )
    if event.edge_device_id != device.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Dispositivo no autorizado para modificar este evento.",
        )

    existing_frame_stmt = select(EventFrame).where(
        EventFrame.event_id == event.id,
        EventFrame.sequence_number == sequence_number,
    )
    existing_frame = (await db.execute(existing_frame_stmt)).scalar_one_or_none()
    if existing_frame is not None:
        response.status_code = status.HTTP_200_OK
        return FrameUploadResponse(
            frame_id=existing_frame.id,
            event_id=event.id,
            sequence_number=existing_frame.sequence_number,
            frames_received=event.frames_received,
            is_first=existing_frame.sequence_number == 1,
            is_final=existing_frame.is_final,
            event_status=event.status,
            duplicate=True,
        )

    resolved_is_first = bool(
        sequence_number == 1 if is_first is None else (is_first and sequence_number == 1)
    )
    effective_is_final = bool(is_final or sequence_number >= settings.MAX_EVENT_FRAMES)
    raw_bytes = await file.read(settings.MAX_FRAME_SIZE_BYTES + 1)
    try:
        storage_path = validate_and_save_frame_jpeg(
            storage_dir=settings.STORAGE_DIR,
            client_id=event.client_id,
            event_id=event.id,
            sequence_number=sequence_number,
            content_type=file.content_type,
            data=raw_bytes,
            max_bytes=settings.MAX_FRAME_SIZE_BYTES,
        )
    except InvalidFrameError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    frame = EventFrame(
        event_id=event.id,
        sequence_number=sequence_number,
        storage_path=storage_path,
        captured_at=_ensure_utc(captured_at),
        person_present=person_present,
        is_final=effective_is_final,
    )
    db.add(frame)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raced_frame = (await db.execute(existing_frame_stmt)).scalar_one_or_none()
        raced_event = await db.get(Event, event_id)
        if raced_frame is not None and raced_event is not None:
            response.status_code = status.HTTP_200_OK
            return FrameUploadResponse(
                frame_id=raced_frame.id,
                event_id=raced_event.id,
                sequence_number=raced_frame.sequence_number,
                frames_received=raced_event.frames_received,
                is_first=raced_frame.sequence_number == 1,
                is_final=raced_frame.is_final,
                event_status=raced_event.status,
                duplicate=True,
            )
        raise

    agg_stmt = select(
        func.count(EventFrame.id),
        func.max(EventFrame.sequence_number),
    ).where(EventFrame.event_id == event.id)
    total_frames_raw, max_seq_raw = (await db.execute(agg_stmt)).one()
    total_frames = int(total_frames_raw or 0)
    max_seq = int(max_seq_raw or 0)
    event.frames_received = total_frames
    if sequence_number >= max_seq:
        event.person_still_present = person_present

    pipeline = BiometricONNXPipeline(settings=settings)
    ai_decision = None
    if not pipeline.is_ready():
        ai_decision = await evaluate_and_apply_event_decision(
            db=db,
            event=event,
            frame=frame,
            face_output=None,
            settings=settings,
        )

    if effective_is_final and event.status == "RECEIVING_FRAMES":
        event.status = "PENDING_REVIEW"
        if event.closed_at is None:
            event.closed_at = datetime.now(UTC)

    await db.commit()
    await db.refresh(frame)
    await db.refresh(event)

    await broker.enqueue_face_eval(
        {
            "event_id": str(event.id),
            "frame_id": str(frame.id),
            "client_id": str(event.client_id),
            "image_path": frame.storage_path,
            "sequence_number": frame.sequence_number,
            "person_present": frame.person_present,
            "is_first": resolved_is_first,
            "is_final": frame.is_final,
        }
    )

    await broker.publish_operator_event(
        "EVENT_FRAME_RECEIVED",
        {
            "event_id": str(event.id),
            "sequence_number": frame.sequence_number,
            "frames_received": event.frames_received,
            "frame_url": _frame_url(event.id, frame.sequence_number),
            "person_present": frame.person_present,
            "is_first": resolved_is_first,
            "is_final": frame.is_final,
            "status": event.status,
            "closed_at": _ensure_utc(event.closed_at).isoformat() if event.closed_at else None,
            "face_match": str(event.matched_identity_id)
            if event.matched_identity_id
            else None,
        },
    )
    if ai_decision is not None:
        await broker.publish_operator_event("EVENT_AI_DECISION", ai_decision)

    return FrameUploadResponse(
        frame_id=frame.id,
        event_id=event.id,
        sequence_number=frame.sequence_number,
        frames_received=event.frames_received,
        is_first=resolved_is_first,
        is_final=frame.is_final,
        event_status=event.status,
        duplicate=False,
        ai_decision=ai_decision,
    )


@router.get("", response_model=EventListResponse)
async def list_events(
    _: Annotated[Operator, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    priority: Annotated[str | None, Query()] = None,
    outcome: Annotated[str | None, Query()] = None,
    client_id: Annotated[uuid.UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> EventListResponse:
    filters = []
    if status_filter:
        filters.append(Event.status == status_filter)
    if priority:
        filters.append(Event.priority == priority)
    if outcome:
        filters.append(Event.outcome == outcome)
    if client_id is not None:
        filters.append(Event.client_id == client_id)

    count_stmt = select(func.count(Event.id))
    if filters:
        count_stmt = count_stmt.where(*filters)
    total = int((await db.execute(count_stmt)).scalar_one() or 0)

    stmt = (
        select(Event, Client.name, EdgeDevice.device_uid, Camera)
        .join(Client, Event.client_id == Client.id)
        .join(EdgeDevice, Event.edge_device_id == EdgeDevice.id)
        .outerjoin(Camera, Event.camera_id == Camera.id)
        .options(selectinload(Event.verdicts))
    )
    if filters:
        stmt = stmt.where(*filters)
    stmt = (
        stmt.order_by(Event.detected_at.desc(), Event.received_at.desc())
        .limit(limit)
        .offset(offset)
    )

    rows = (await db.execute(stmt)).all()
    items = []
    for ev, c_name, d_uid, cam in rows:
        latest_verdict = (
            max(ev.verdicts, key=lambda item: (item.created_at, str(item.id))).verdict
            if ev.verdicts
            else None
        )
        items.append(
            _build_event_summary(
                event=ev,
                client_name=c_name,
                device_uid=d_uid,
                camera=cam,
                latest_verdict=latest_verdict,
            )
        )
    return EventListResponse(total=total, items=items)


@router.get("/{event_id}", response_model=EventDetailOut)
async def get_event_detail(
    event_id: uuid.UUID,
    _: Annotated[Operator, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> EventDetailOut:
    stmt = (
        select(Event, Client.name, EdgeDevice.device_uid, Camera)
        .join(Client, Event.client_id == Client.id)
        .join(EdgeDevice, Event.edge_device_id == EdgeDevice.id)
        .outerjoin(Camera, Event.camera_id == Camera.id)
        .options(selectinload(Event.frames), selectinload(Event.verdicts))
        .where(Event.id == event_id)
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Evento no encontrado."
        )

    event, client_name, device_uid, camera = row
    frames_out = [
        EventFrameOut(
            id=f.id,
            sequence_number=f.sequence_number,
            frame_url=_frame_url(event.id, f.sequence_number),
            captured_at=f.captured_at,
            person_present=f.person_present,
            is_first=f.sequence_number == 1,
            is_final=f.is_final,
            face_detected=f.face_detected,
            face_bbox_json=f.face_bbox_json,
            liveness_score=f.liveness_score,
        )
        for f in sorted(event.frames, key=lambda item: item.sequence_number)
    ]
    verdicts_out = [
        VerdictOut.model_validate(v)
        for v in sorted(event.verdicts, key=lambda item: (item.created_at, str(item.id)))
    ]
    latest_verdict = verdicts_out[-1].verdict if verdicts_out else None
    summary = _build_event_summary(
        event=event,
        client_name=client_name,
        device_uid=device_uid,
        camera=camera,
        latest_verdict=latest_verdict,
    )
    return EventDetailOut(
        **summary.model_dump(),
        initial_bbox=event.initial_bbox_json,
        frames=frames_out,
        verdicts=verdicts_out,
    )


@router.get("/{event_id}/frames/{sequence_number}")
async def download_event_frame(
    event_id: uuid.UUID,
    sequence_number: int,
    _: Annotated[Operator, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> FileResponse:
    stmt = select(EventFrame).where(
        EventFrame.event_id == event_id,
        EventFrame.sequence_number == sequence_number,
    )
    frame = (await db.execute(stmt)).scalar_one_or_none()
    if frame is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Frame no encontrado."
        )

    settings = get_settings()
    try:
        resolved_path = resolve_frame_file_path(
            settings.STORAGE_DIR, frame.storage_path
        )
    except InvalidFrameError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return FileResponse(path=resolved_path, media_type="image/jpeg")


@router.post(
    "/{event_id}/verdict",
    response_model=VerdictOut,
    status_code=status.HTTP_201_CREATED,
)
async def submit_verdict(
    event_id: uuid.UUID,
    body: VerdictCreateRequest,
    operator: Annotated[Operator, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> VerdictOut:
    event = await db.get(Event, event_id)
    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Evento no encontrado."
        )

    now = datetime.now(UTC)
    response_time_ms = body.response_time_ms
    if response_time_ms is None and event.received_at is not None:
        response_time_ms = max(
            0, int((now - _ensure_utc(event.received_at)).total_seconds() * 1000)
        )

    verdict = OperatorVerdict(
        event_id=event.id,
        operator_id=operator.id,
        verdict=body.verdict,
        response_time_ms=response_time_ms,
        notes=body.notes,
    )
    db.add(verdict)
    event.status = "RESOLVED"
    if body.verdict == "CONFIRMED_THREAT":
        event.priority = "CRITICAL"
    if event.closed_at is None:
        event.closed_at = now

    await db.commit()
    await db.refresh(verdict)

    await broker.publish_operator_event(
        "EVENT_VERDICT_UPDATED",
        {
            "event_id": str(event.id),
            "verdict": verdict.verdict,
            "operator_id": str(operator.id),
            "status": event.status,
            "priority": event.priority,
            "response_time_ms": verdict.response_time_ms,
        },
    )
    return VerdictOut.model_validate(verdict)

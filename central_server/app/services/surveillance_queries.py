from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.entities import Camera, Client, EdgeDevice, Event


def ensure_utc(dt: datetime) -> datetime:
    """Normaliza un datetime a UTC con timezone explícita."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def frame_url(event_id: uuid.UUID, sequence_number: int) -> str:
    return f"/api/v1/events/{event_id}/frames/{sequence_number}"


def resolve_camera_filter(camera_id: str | None) -> tuple[uuid.UUID | None, int | None]:
    """Interpreta camera_id como UUID de cámara o como número de canal ASCII (1..64)."""
    if camera_id is None:
        return None, None
    cleaned = camera_id.strip()
    if not cleaned:
        return None, None
    if cleaned.isascii() and cleaned.isdigit():
        channel = int(cleaned)
        if not (1 <= channel <= 64):
            raise ValueError("El número de canal de cámara debe estar entre 1 y 64.")
        return None, channel
    return uuid.UUID(cleaned), None


def latest_verdict(event: Event) -> str | None:
    if not event.verdicts:
        return None
    return max(event.verdicts, key=lambda item: (item.created_at, str(item.id))).verdict


def _build_event_filters(
    *,
    status: str | None = None,
    priority: str | None = None,
    outcome: str | None = None,
    client_id: uuid.UUID | None = None,
    camera_uuid: uuid.UUID | None = None,
    camera_channel: int | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> list[Any]:
    filters: list[Any] = []
    if status:
        filters.append(Event.status == status)
    if priority:
        filters.append(Event.priority == priority)
    if outcome:
        filters.append(Event.outcome == outcome)
    if client_id is not None:
        filters.append(Event.client_id == client_id)
    if camera_uuid is not None:
        filters.append(Event.camera_id == camera_uuid)
    if camera_channel is not None:
        filters.append(Event.camera_channel == camera_channel)
    if date_from is not None:
        filters.append(Event.detected_at >= ensure_utc(date_from))
    if date_to is not None:
        filters.append(Event.detected_at <= ensure_utc(date_to))
    return filters


async def list_events_with_context(
    db: AsyncSession,
    *,
    status: str | None = None,
    priority: str | None = None,
    outcome: str | None = None,
    client_id: uuid.UUID | None = None,
    camera_uuid: uuid.UUID | None = None,
    camera_channel: int | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
    include_frames: bool = False,
) -> tuple[int, list[tuple[Event, str | None, str | None, Camera | None, str | None]]]:
    filters = _build_event_filters(
        status=status,
        priority=priority,
        outcome=outcome,
        client_id=client_id,
        camera_uuid=camera_uuid,
        camera_channel=camera_channel,
        date_from=date_from,
        date_to=date_to,
    )

    count_stmt = select(func.count(Event.id))
    if filters:
        count_stmt = count_stmt.where(*filters)
    total = int((await db.execute(count_stmt)).scalar_one() or 0)

    options = [selectinload(Event.verdicts)]
    if include_frames:
        options.append(selectinload(Event.frames))

    stmt = (
        select(Event, Client.name, EdgeDevice.device_uid, Camera)
        .join(Client, Event.client_id == Client.id)
        .join(EdgeDevice, Event.edge_device_id == EdgeDevice.id)
        .outerjoin(Camera, Event.camera_id == Camera.id)
        .options(*options)
    )
    if filters:
        stmt = stmt.where(*filters)
    stmt = (
        stmt.order_by(Event.detected_at.desc(), Event.received_at.desc())
        .limit(limit)
        .offset(offset)
    )

    rows = (await db.execute(stmt)).all()
    results = [
        (ev, c_name, d_uid, cam, latest_verdict(ev))
        for ev, c_name, d_uid, cam in rows
    ]
    return total, results


async def get_event_with_context(
    db: AsyncSession,
    event_id: uuid.UUID,
) -> tuple[Event, str | None, str | None, Camera | None] | None:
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
        return None
    event, client_name, device_uid, camera = row
    return event, client_name, device_uid, camera


async def get_camera_stats_summary(
    db: AsyncSession,
    *,
    camera_id: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> dict[str, Any]:
    camera_uuid, camera_channel = resolve_camera_filter(camera_id)
    filters = _build_event_filters(
        camera_uuid=camera_uuid,
        camera_channel=camera_channel,
        date_from=date_from,
        date_to=date_to,
    )

    sev_stmt = select(Event.priority, func.count(Event.id))
    if filters:
        sev_stmt = sev_stmt.where(*filters)
    sev_stmt = sev_stmt.group_by(Event.priority)
    sev_rows = (await db.execute(sev_stmt)).all()

    by_severity: dict[str, int] = {
        "LOW": 0,
        "MEDIUM": 0,
        "HIGH": 0,
        "CRITICAL": 0,
    }
    total_evaluations = 0
    for priority_val, cnt in sev_rows:
        sev = (priority_val or "MEDIUM").upper()
        count_int = int(cnt)
        by_severity[sev] = by_severity.get(sev, 0) + count_int
        total_evaluations += count_int

    stmt = select(Event).options(selectinload(Event.verdicts))
    if filters:
        stmt = stmt.where(*filters)
    events = (await db.execute(stmt)).scalars().all()

    by_hitl_status: dict[str, int] = {
        "PENDING": 0,
        "CONFIRMED": 0,
        "FALSE_POSITIVE": 0,
    }
    by_verdict: dict[str, int] = {
        "CONFIRMED_THREAT": 0,
        "FALSE_POSITIVE": 0,
        "TRANSIT_BENIGN": 0,
        "TRUSTED_PERSON": 0,
    }

    for ev in events:
        verdict = latest_verdict(ev)
        if verdict is None:
            by_hitl_status["PENDING"] += 1
        elif verdict == "CONFIRMED_THREAT":
            by_hitl_status["CONFIRMED"] += 1
            by_verdict["CONFIRMED_THREAT"] += 1
        elif verdict == "FALSE_POSITIVE":
            by_hitl_status["FALSE_POSITIVE"] += 1
            by_verdict["FALSE_POSITIVE"] += 1
        else:
            by_verdict[verdict] = by_verdict.get(verdict, 0) + 1
            by_hitl_status["CONFIRMED"] += 1

    return {
        "camera_id": camera_id,
        "date_from": ensure_utc(date_from) if date_from else None,
        "date_to": ensure_utc(date_to) if date_to else None,
        "total_evaluations": total_evaluations,
        "by_severity": by_severity,
        "by_hitl_status": by_hitl_status,
        "by_verdict": by_verdict,
        "generated_at": datetime.now(UTC),
    }


async def list_registered_cameras(
    db: AsyncSession,
) -> list[tuple[Camera, EdgeDevice, Client]]:
    stmt = (
        select(Camera, EdgeDevice, Client)
        .join(EdgeDevice, Camera.edge_device_id == EdgeDevice.id)
        .join(Client, Camera.client_id == Client.id)
        .order_by(Client.code.asc(), EdgeDevice.device_uid.asc(), Camera.channel_number.asc())
    )
    rows = (await db.execute(stmt)).all()
    return [(cam, dev, client) for cam, dev, client in rows]

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.mcp.schemas import (
    CameraStatsOutput,
    CameraStatusItem,
    EventEvidenceOutput,
    EvidenceFrameItem,
    GetCameraStatsInput,
    GetEventEvidenceInput,
    ListCamerasInput,
    ListCamerasOutput,
    ListRiskEventsInput,
    ListRiskEventsOutput,
    RiskEventItem,
)
from app.services.surveillance_queries import (
    ensure_utc,
    frame_url,
    get_camera_stats_summary,
    get_event_with_context,
    latest_verdict,
    list_events_with_context,
    list_registered_cameras,
    resolve_camera_filter,
)


class MCPToolNotFoundError(LookupError):
    """El recurso solicitado por una tool MCP no existe."""


ToolHandler = Callable[[AsyncSession, BaseModel], Awaitable[BaseModel]]


async def _exec_list_risk_events(
    db: AsyncSession, params: BaseModel
) -> ListRiskEventsOutput:
    assert isinstance(params, ListRiskEventsInput)
    camera_uuid, camera_channel = resolve_camera_filter(params.camera_id)
    total, rows = await list_events_with_context(
        db,
        status=params.status,
        priority=params.severity,
        camera_uuid=camera_uuid,
        camera_channel=camera_channel,
        date_from=params.date_from,
        date_to=params.date_to,
        limit=params.limit,
        offset=0,
        include_frames=True,
    )
    items: list[RiskEventItem] = []
    for ev, c_name, d_uid, cam, ev_verdict in rows:
        sorted_frames = sorted(ev.frames, key=lambda f: f.sequence_number)
        items.append(
            RiskEventItem(
                id=ev.id,
                camera_id=ev.camera_id,
                camera_channel=ev.camera_channel,
                camera_label=(cam.zone_label or cam.name) if cam is not None else None,
                device_uid=d_uid,
                client_name=c_name,
                severity=ev.priority,
                status=ev.status,
                outcome=ev.outcome,
                latest_verdict=ev_verdict,
                frames_received=ev.frames_received,
                frame_urls=[frame_url(ev.id, f.sequence_number) for f in sorted_frames],
                detected_at=ensure_utc(ev.detected_at),
                received_at=ensure_utc(ev.received_at),
                closed_at=ensure_utc(ev.closed_at) if ev.closed_at else None,
            )
        )
    return ListRiskEventsOutput(
        total=total,
        count=len(items),
        items=items,
        generated_at=datetime.now(UTC),
    )


async def _exec_get_event_evidence(
    db: AsyncSession, params: BaseModel
) -> EventEvidenceOutput:
    assert isinstance(params, GetEventEvidenceInput)
    row = await get_event_with_context(db, params.event_id)
    if row is None:
        raise MCPToolNotFoundError(f"Evento {params.event_id} no encontrado.")

    ev, c_name, d_uid, cam = row
    ev_latest_verdict = latest_verdict(ev)
    frames = [
        EvidenceFrameItem(
            sequence_number=f.sequence_number,
            frame_url=frame_url(ev.id, f.sequence_number),
            captured_at=ensure_utc(f.captured_at),
            person_present=f.person_present,
            is_final=f.is_final,
            face_detected=f.face_detected,
            liveness_score=f.liveness_score,
        )
        for f in sorted(ev.frames, key=lambda item: item.sequence_number)
    ]
    return EventEvidenceOutput(
        id=ev.id,
        camera_id=ev.camera_id,
        camera_channel=ev.camera_channel,
        camera_label=(cam.zone_label or cam.name) if cam is not None else None,
        device_uid=d_uid,
        client_name=c_name,
        severity=ev.priority,
        status=ev.status,
        outcome=ev.outcome,
        latest_verdict=ev_latest_verdict,
        threat_tags=ev.threat_tags_json,
        yolo_confidence=ev.yolo_confidence,
        initial_bbox=ev.initial_bbox_json,
        frames=frames,
        detected_at=ensure_utc(ev.detected_at),
        received_at=ensure_utc(ev.received_at),
        closed_at=ensure_utc(ev.closed_at) if ev.closed_at else None,
    )


async def _exec_get_camera_stats(
    db: AsyncSession, params: BaseModel
) -> CameraStatsOutput:
    assert isinstance(params, GetCameraStatsInput)
    summary = await get_camera_stats_summary(
        db,
        camera_id=params.camera_id,
        date_from=params.date_from,
        date_to=params.date_to,
    )
    return CameraStatsOutput(**summary)


async def _exec_list_cameras(
    db: AsyncSession, params: BaseModel
) -> ListCamerasOutput:
    assert isinstance(params, ListCamerasInput)
    rows = await list_registered_cameras(db)
    cameras = [
        CameraStatusItem(
            camera_id=cam.id,
            client_code=client.code,
            client_name=client.name,
            device_uid=dev.device_uid,
            device_status=dev.status,
            channel_number=cam.channel_number,
            name=cam.name,
            zone_label=cam.zone_label,
            is_active=cam.is_active,
            last_heartbeat_at=(
                ensure_utc(dev.last_heartbeat_at) if dev.last_heartbeat_at else None
            ),
        )
        for cam, dev, client in rows
    ]
    return ListCamerasOutput(
        total=len(cameras),
        cameras=cameras,
        generated_at=datetime.now(UTC),
    )


TOOL_REGISTRY: dict[str, dict[str, Any]] = {
    "list_risk_events": {
        "description": (
            "Lista eventos de vigilancia filtrados por severidad (LOW/MEDIUM/HIGH/CRITICAL), "
            "cámara, rango de fechas y estado. Solo lectura."
        ),
        "input_model": ListRiskEventsInput,
        "handler": _exec_list_risk_events,
    },
    "get_event_evidence": {
        "description": (
            "Obtiene el detalle completo y la lista de frames de evidencia de un evento puntual. "
            "Solo lectura."
        ),
        "input_model": GetEventEvidenceInput,
        "handler": _exec_get_event_evidence,
    },
    "get_camera_stats": {
        "description": (
            "Devuelve el total de evaluaciones y el desglose por severidad y estado HITL "
            "(PENDING, CONFIRMED, FALSE_POSITIVE) por cámara y rango de fechas. Solo lectura."
        ),
        "input_model": GetCameraStatsInput,
        "handler": _exec_get_camera_stats,
    },
    "list_cameras": {
        "description": (
            "Lista las cámaras registradas, su dispositivo Edge asociado, estado y último heartbeat. "
            "Solo lectura."
        ),
        "input_model": ListCamerasInput,
        "handler": _exec_list_cameras,
    },
}


def list_tool_definitions() -> list[dict[str, Any]]:
    definitions: list[dict[str, Any]] = []
    for name, meta in TOOL_REGISTRY.items():
        input_model: type[BaseModel] = meta["input_model"]
        definitions.append(
            {
                "name": name,
                "description": meta["description"],
                "inputSchema": input_model.model_json_schema(),
            }
        )
    return definitions

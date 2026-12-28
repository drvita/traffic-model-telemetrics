from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SeverityLevel = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]


def _validate_camera_id(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if cleaned.isascii() and cleaned.isdigit():
        channel = int(cleaned)
        if not (1 <= channel <= 64):
            raise ValueError("El canal de cámara debe estar entre 1 y 64.")
        return str(channel)
    try:
        return str(UUID(cleaned))
    except ValueError as exc:
        raise ValueError("camera_id debe ser un UUID válido o un canal numérico (1..64).") from exc


def _parse_iso_utc(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return None
        if cleaned.endswith("Z"):
            cleaned = f"{cleaned[:-1]}+00:00"
        parsed = datetime.fromisoformat(cleaned)
    else:
        parsed = value
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ListRiskEventsInput(_StrictModel):
    severity: SeverityLevel | None = Field(
        default=None,
        description="Filtrar por severidad de riesgo: LOW, MEDIUM, HIGH o CRITICAL.",
    )
    camera_id: str | None = Field(
        default=None,
        max_length=64,
        description="UUID de la cámara o número de canal (ej. '4').",
    )
    date_from: datetime | None = Field(
        default=None,
        description="Fecha/hora inicial ISO 8601 con timezone.",
    )
    date_to: datetime | None = Field(
        default=None,
        description="Fecha/hora final ISO 8601 con timezone.",
    )
    status: str | None = Field(
        default=None,
        max_length=32,
        description="Filtrar por estado del evento (ej. PENDING_REVIEW, RESOLVED).",
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=100,
        description="Número máximo de eventos a retornar (1..100).",
    )

    @field_validator("camera_id", mode="before")
    @classmethod
    def _validate_cam(cls, value: str | None) -> str | None:
        return _validate_camera_id(value)

    @field_validator("date_from", "date_to", mode="before")
    @classmethod
    def _normalize_dates(cls, value: datetime | str | None) -> datetime | None:
        return _parse_iso_utc(value)

    @model_validator(mode="after")
    def _validate_date_range(self) -> ListRiskEventsInput:
        if self.date_from is not None and self.date_to is not None and self.date_from > self.date_to:
            raise ValueError("date_from no puede ser posterior a date_to.")
        return self


class RiskEventItem(_StrictModel):
    id: UUID
    camera_id: UUID | None = None
    camera_channel: int
    camera_label: str | None = None
    device_uid: str | None = None
    client_name: str | None = None
    severity: str
    status: str
    outcome: str
    latest_verdict: str | None = None
    frames_received: int
    frame_urls: list[str]
    detected_at: datetime
    received_at: datetime
    closed_at: datetime | None = None

    @field_validator("detected_at", "received_at", "closed_at", mode="after")
    @classmethod
    def _ensure_tz(cls, value: datetime | None) -> datetime | None:
        return _parse_iso_utc(value)


class ListRiskEventsOutput(_StrictModel):
    total: int
    count: int
    items: list[RiskEventItem]
    generated_at: datetime

    @field_validator("generated_at", mode="after")
    @classmethod
    def _ensure_tz(cls, value: datetime) -> datetime:
        return _parse_iso_utc(value)  # type: ignore[return-value]


class GetEventEvidenceInput(_StrictModel):
    event_id: UUID = Field(description="UUID del evento a inspeccionar.")


class EvidenceFrameItem(_StrictModel):
    sequence_number: int
    frame_url: str
    captured_at: datetime
    person_present: bool
    is_final: bool
    face_detected: bool | None = None
    liveness_score: float | None = None

    @field_validator("captured_at", mode="after")
    @classmethod
    def _ensure_tz(cls, value: datetime) -> datetime:
        return _parse_iso_utc(value)  # type: ignore[return-value]


class EventEvidenceOutput(_StrictModel):
    id: UUID
    camera_id: UUID | None = None
    camera_channel: int
    camera_label: str | None = None
    device_uid: str | None = None
    client_name: str | None = None
    severity: str
    status: str
    outcome: str
    latest_verdict: str | None = None
    threat_tags: list[str] | None = None
    yolo_confidence: float
    initial_bbox: list[Any]
    frames: list[EvidenceFrameItem]
    detected_at: datetime
    received_at: datetime
    closed_at: datetime | None = None

    @field_validator("detected_at", "received_at", "closed_at", mode="after")
    @classmethod
    def _ensure_tz(cls, value: datetime | None) -> datetime | None:
        return _parse_iso_utc(value)


class GetCameraStatsInput(_StrictModel):
    camera_id: str | None = Field(
        default=None,
        max_length=64,
        description="UUID de la cámara o número de canal (ej. '4'). Omitir para todas.",
    )
    date_from: datetime | None = Field(
        default=None,
        description="Fecha/hora inicial ISO 8601 con timezone.",
    )
    date_to: datetime | None = Field(
        default=None,
        description="Fecha/hora final ISO 8601 con timezone.",
    )

    @field_validator("camera_id", mode="before")
    @classmethod
    def _validate_cam(cls, value: str | None) -> str | None:
        return _validate_camera_id(value)

    @field_validator("date_from", "date_to", mode="before")
    @classmethod
    def _normalize_dates(cls, value: datetime | str | None) -> datetime | None:
        return _parse_iso_utc(value)

    @model_validator(mode="after")
    def _validate_date_range(self) -> GetCameraStatsInput:
        if self.date_from is not None and self.date_to is not None and self.date_from > self.date_to:
            raise ValueError("date_from no puede ser posterior a date_to.")
        return self


class CameraStatsOutput(_StrictModel):
    camera_id: str | None = None
    date_from: datetime | None = None
    date_to: datetime | None = None
    total_evaluations: int
    by_severity: dict[str, int]
    by_hitl_status: dict[str, int]
    by_verdict: dict[str, int]
    generated_at: datetime

    @field_validator("date_from", "date_to", "generated_at", mode="after")
    @classmethod
    def _ensure_tz(cls, value: datetime | None) -> datetime | None:
        return _parse_iso_utc(value)


class ListCamerasInput(_StrictModel):
    pass


class CameraStatusItem(_StrictModel):
    camera_id: UUID
    client_code: str
    client_name: str
    device_uid: str
    device_status: str
    channel_number: int
    name: str
    zone_label: str | None = None
    is_active: bool
    last_heartbeat_at: datetime | None = None

    @field_validator("last_heartbeat_at", mode="after")
    @classmethod
    def _ensure_tz(cls, value: datetime | None) -> datetime | None:
        return _parse_iso_utc(value)


class ListCamerasOutput(_StrictModel):
    total: int
    cameras: list[CameraStatusItem]
    generated_at: datetime

    @field_validator("generated_at", mode="after")
    @classmethod
    def _ensure_tz(cls, value: datetime) -> datetime:
        return _parse_iso_utc(value)  # type: ignore[return-value]

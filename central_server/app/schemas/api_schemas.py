from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_SAFE_DEVICE_UID_PATTERN = r"^[a-zA-Z0-9_-]+$"


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=72)

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if "@" not in cleaned or "." not in cleaned.split("@", 1)[-1]:
            raise ValueError("Formato de email inválido.")
        return cleaned


class OperatorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    full_name: str
    role: str
    is_active: bool


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    operator: OperatorOut


class EventCreateRequest(BaseModel):
    client_event_uuid: UUID
    device_id: str = Field(
        min_length=1, max_length=120, pattern=_SAFE_DEVICE_UID_PATTERN
    )
    camera_channel: int = Field(ge=1, le=64)
    detected_at: datetime
    confidence: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    bbox: list[int] = Field(min_length=4, max_length=4)
    model: str = Field(default="yolo11n", min_length=1, max_length=64)


class EventCreateResponse(BaseModel):
    event_id: UUID
    id: UUID
    client_event_uuid: UUID
    status: str
    priority: str
    duplicate: bool = False


class FrameUploadResponse(BaseModel):
    frame_id: UUID
    event_id: UUID
    sequence_number: int
    frames_received: int
    is_first: bool = False
    is_final: bool
    event_status: str = "RECEIVING_FRAMES"
    duplicate: bool = False
    ai_decision: dict[str, Any] | None = None


class VerdictCreateRequest(BaseModel):
    verdict: Literal[
        "FALSE_POSITIVE", "TRANSIT_BENIGN", "TRUSTED_PERSON", "CONFIRMED_THREAT"
    ]
    response_time_ms: int | None = Field(default=None, ge=0)
    notes: str | None = Field(default=None, max_length=2000)


class VerdictOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    event_id: UUID
    operator_id: UUID
    verdict: str
    response_time_ms: int | None = None
    notes: str | None = None
    created_at: datetime


class EventFrameOut(BaseModel):
    id: UUID
    sequence_number: int
    frame_url: str
    captured_at: datetime
    person_present: bool
    is_first: bool = False
    is_final: bool
    face_detected: bool | None = None
    face_bbox_json: list[Any] | None = None
    liveness_score: float | None = None


class EventSummaryOut(BaseModel):
    id: UUID
    client_event_uuid: UUID
    client_id: UUID
    client_name: str | None = None
    edge_device_id: UUID
    device_uid: str | None = None
    camera_channel: int
    camera_label: str | None = None
    status: str
    outcome: str
    priority: str
    yolo_confidence: float
    frames_received: int
    person_still_present: bool
    matched_identity_id: UUID | None = None
    face_similarity: float | None = None
    threat_tags: list[str] | None = None
    latest_verdict: str | None = None
    detected_at: datetime
    received_at: datetime
    closed_at: datetime | None = None


class EventDetailOut(EventSummaryOut):
    initial_bbox: list[Any]
    frames: list[EventFrameOut]
    verdicts: list[VerdictOut]


class EventListResponse(BaseModel):
    total: int
    items: list[EventSummaryOut]


class HeartbeatRequest(BaseModel):
    device_id: str = Field(
        min_length=1, max_length=120, pattern=_SAFE_DEVICE_UID_PATTERN
    )
    cpu_temp_c: float = Field(default=0.0, allow_inf_nan=False)
    cpu_percent: float = Field(default=0.0, ge=0.0, le=100.0, allow_inf_nan=False)
    ram_percent: float = Field(default=0.0, ge=0.0, le=100.0, allow_inf_nan=False)
    cameras_online: list[int] = Field(default_factory=list)
    cameras_offline: list[int] = Field(default_factory=list)


class HeartbeatResponse(BaseModel):
    status: str = "ok"
    device_uid: str
    last_heartbeat_at: datetime


class LiveStartRequest(BaseModel):
    camera_channel: int = Field(default=1, ge=1, le=64)
    ttl_seconds: float = Field(default=60.0, ge=1.0, le=300.0, allow_inf_nan=False)


class LiveCommandResponse(BaseModel):
    action: str | None = None
    camera_channel: int | None = None
    ttl_seconds: float | None = None


class ClientCreateRequest(BaseModel):
    code: str = Field(min_length=2, max_length=64, pattern=_SAFE_DEVICE_UID_PATTERN)
    name: str = Field(min_length=2, max_length=200)
    address: str | None = Field(default=None, max_length=500)
    contact_phone: str | None = Field(default=None, max_length=40)
    timezone: str = Field(default="America/Mexico_City", max_length=64)


class ClientOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    code: str
    name: str
    address: str | None = None
    contact_phone: str | None = None
    timezone: str
    is_active: bool
    created_at: datetime


class EdgeDeviceCreateRequest(BaseModel):
    device_uid: str = Field(
        min_length=2, max_length=120, pattern=_SAFE_DEVICE_UID_PATTERN
    )
    hostname_lan: str | None = Field(default=None, max_length=120)
    firmware_version: str | None = Field(default=None, max_length=64)


class EdgeDeviceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    client_id: UUID
    device_uid: str
    hostname_lan: str | None = None
    firmware_version: str | None = None
    status: str
    last_heartbeat_at: datetime | None = None
    created_at: datetime


class EdgeDeviceCreatedOut(EdgeDeviceOut):
    api_key: str


class CameraCreateRequest(BaseModel):
    edge_device_id: UUID
    channel_number: int = Field(ge=1, le=64)
    name: str = Field(min_length=1, max_length=120)
    zone_label: str | None = Field(default=None, max_length=120)


class CameraOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    client_id: UUID
    edge_device_id: UUID
    channel_number: int
    name: str
    zone_label: str | None = None
    is_active: bool


class FaceIdentityCreateRequest(BaseModel):
    client_id: UUID | None = None
    category: Literal["TRUSTED", "INTRUDER", "SUSPECT", "UNKNOWN"]
    display_name: str | None = Field(default=None, max_length=200)
    embedding: list[float] = Field(min_length=512, max_length=512)
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("embedding")
    @classmethod
    def _validate_embedding(cls, value: list[float]) -> list[float]:
        if any(not math.isfinite(float(v)) for v in value):
            raise ValueError("El vector embedding contiene valores no finitos.")
        norm = math.sqrt(sum(float(v) * float(v) for v in value))
        if norm <= 1e-8:
            raise ValueError("El vector embedding no puede ser nulo.")
        return [float(v) / norm for v in value]

    @model_validator(mode="after")
    def _validate_tenant_isolation(self) -> FaceIdentityCreateRequest:
        if self.category == "TRUSTED" and self.client_id is None:
            raise ValueError(
                "Las identidades TRUSTED deben asociarse obligatoriamente a un client_id."
            )
        return self


class FaceIdentityOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    client_id: UUID | None = None
    category: str
    display_name: str | None = None
    notes: str | None = None
    is_active: bool
    created_at: datetime
    updated_at: datetime

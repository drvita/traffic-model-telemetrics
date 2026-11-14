"""Esquema inicial HITL + Resiliencia Edge + Vectores pgvector (512d)

Revision ID: 20261114_0001
Revises:
Create Date: 2026-11-14 13:50:00
"""
from __future__ import annotations

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261114_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute('CREATE EXTENSION IF NOT EXISTS "uuid-ossp"')

    op.create_table(
        "clients",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column("contact_phone", sa.String(length=40), nullable=True),
        sa.Column("timezone", sa.String(length=64), nullable=False, server_default="America/Mexico_City"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("code", name="uq_clients_code"),
    )
    op.create_index("ix_clients_code", "clients", ["code"])

    op.create_table(
        "edge_devices",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("client_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("clients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("device_uid", sa.String(length=120), nullable=False),
        sa.Column("api_key_hash", sa.String(length=255), nullable=False),
        sa.Column("hostname_lan", sa.String(length=120), nullable=True),
        sa.Column("firmware_version", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="OFFLINE"),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("telemetry_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("device_uid", name="uq_edge_devices_device_uid"),
    )
    op.create_index("ix_edge_devices_client_id", "edge_devices", ["client_id"])
    op.create_index("ix_edge_devices_device_uid", "edge_devices", ["device_uid"])

    op.create_table(
        "cameras",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("client_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("clients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("edge_device_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("edge_devices.id", ondelete="CASCADE"), nullable=False),
        sa.Column("channel_number", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("zone_label", sa.String(length=120), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.UniqueConstraint("edge_device_id", "channel_number", name="uq_cameras_device_channel"),
    )
    op.create_index("ix_cameras_client_id", "cameras", ["client_id"])
    op.create_index("ix_cameras_edge_device_id", "cameras", ["edge_device_id"])

    op.create_table(
        "operators",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("full_name", sa.String(length=200), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False, server_default="OPERATOR"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("email", name="uq_operators_email"),
    )
    op.create_index("ix_operators_email", "operators", ["email"])

    op.create_table(
        "face_identities",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("client_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("clients.id", ondelete="CASCADE"), nullable=True),
        sa.Column("category", sa.String(length=24), nullable=False, server_default="UNKNOWN"),
        sa.Column("display_name", sa.String(length=200), nullable=True),
        sa.Column("embedding", Vector(512), nullable=False),
        sa.Column("reference_image_path", sa.Text(), nullable=True),
        sa.Column("created_by_operator_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("operators.id", ondelete="SET NULL"), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_face_identities_client_id", "face_identities", ["client_id"])
    op.create_index("ix_face_identities_category", "face_identities", ["category"])
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_face_identities_embedding_hnsw "
        "ON face_identities USING hnsw (embedding vector_cosine_ops)"
    )

    op.create_table(
        "events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("client_event_uuid", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("client_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("clients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("edge_device_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("edge_devices.id", ondelete="CASCADE"), nullable=False),
        sa.Column("camera_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("cameras.id", ondelete="SET NULL"), nullable=True),
        sa.Column("camera_channel", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="RECEIVING_FRAMES"),
        sa.Column("outcome", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column("priority", sa.String(length=16), nullable=False, server_default="MEDIUM"),
        sa.Column("yolo_confidence", sa.Float(), nullable=False),
        sa.Column("initial_bbox_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("matched_identity_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("face_identities.id", ondelete="SET NULL"), nullable=True),
        sa.Column("face_similarity", sa.Float(), nullable=True),
        sa.Column("threat_tags_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("frames_received", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("person_still_present", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("client_event_uuid", name="uq_events_client_event_uuid"),
    )
    op.create_index("ix_events_client_event_uuid", "events", ["client_event_uuid"])
    op.create_index("ix_events_client_id", "events", ["client_id"])
    op.create_index("ix_events_edge_device_id", "events", ["edge_device_id"])
    op.create_index("ix_events_status", "events", ["status"])
    op.create_index("ix_events_outcome", "events", ["outcome"])
    op.create_index("ix_events_priority", "events", ["priority"])
    op.create_index("ix_events_detected_at", "events", ["detected_at"])

    op.create_table(
        "event_frames",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("event_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("storage_path", sa.Text(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("person_present", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("is_final", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("face_detected", sa.Boolean(), nullable=True),
        sa.Column("face_bbox_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("liveness_score", sa.Float(), nullable=True),
        sa.Column("frame_embedding", Vector(512), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("event_id", "sequence_number", name="uq_event_frames_event_seq"),
    )
    op.create_index("ix_event_frames_event_id", "event_frames", ["event_id"])

    op.create_table(
        "operator_verdicts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("event_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("operator_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("operators.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("verdict", sa.String(length=32), nullable=False),
        sa.Column("response_time_ms", sa.Integer(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_operator_verdicts_event_id", "operator_verdicts", ["event_id"])
    op.create_index("ix_operator_verdicts_operator_id", "operator_verdicts", ["operator_id"])


def downgrade() -> None:
    op.drop_table("operator_verdicts")
    op.drop_table("event_frames")
    op.drop_table("events")
    op.execute("DROP INDEX IF EXISTS ix_face_identities_embedding_hnsw")
    op.drop_table("face_identities")
    op.drop_table("operators")
    op.drop_table("cameras")
    op.drop_table("edge_devices")
    op.drop_table("clients")

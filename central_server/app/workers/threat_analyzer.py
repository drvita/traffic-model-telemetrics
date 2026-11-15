from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.models.entities import Event, EventFrame, FaceIdentity
from app.workers.face_pipeline import (
    FaceDetectionOutput,
    cosine_similarity,
    normalize_embedding_l2,
)

_TERMINAL_EVENT_STATUSES = {"RESOLVED", "AUTO_IGNORED_TRUSTED"}
_IDENTIFIED_EVENT_OUTCOMES = {"IDENTIFIED_TRUSTED", "IDENTIFIED_INTRUDER"}


@dataclass(frozen=True)
class IdentityMatch:
    identity: FaceIdentity
    similarity: float


def _coerce_embedding(raw: Any) -> list[float]:
    if raw is None:
        return []
    if hasattr(raw, "tolist"):
        return [float(x) for x in raw.tolist()]
    return [float(x) for x in raw]


async def _find_best_candidate(
    db: AsyncSession,
    norm_embedding: list[float],
    categories: tuple[str, ...],
    scoped_client_id: uuid.UUID | None,
    min_similarity: float,
) -> IdentityMatch | None:
    stmt = select(FaceIdentity).where(
        FaceIdentity.is_active.is_(True),
        FaceIdentity.category.in_(categories),
    )
    if scoped_client_id is not None:
        stmt = stmt.where(FaceIdentity.client_id == scoped_client_id)

    bind = getattr(db, "bind", None)
    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
    if dialect_name == "postgresql":
        distance_expr = FaceIdentity.embedding.cosine_distance(norm_embedding)
        pg_stmt = (
            stmt.add_columns((1.0 - distance_expr).label("similarity"))
            .order_by(distance_expr.asc())
            .limit(1)
        )
        row = (await db.execute(pg_stmt)).first()
        if row is None:
            return None
        identity, sim = row[0], float(row[1])
        return IdentityMatch(identity=identity, similarity=sim) if sim >= min_similarity else None

    candidates = (await db.execute(stmt)).scalars().all()
    best_match: IdentityMatch | None = None
    for candidate in candidates:
        sim = cosine_similarity(norm_embedding, _coerce_embedding(candidate.embedding))
        if sim >= min_similarity and (
            best_match is None or sim > best_match.similarity
        ):
            best_match = IdentityMatch(identity=candidate, similarity=sim)
    return best_match


async def match_identity_in_db(
    db: AsyncSession,
    client_id: uuid.UUID,
    embedding: list[float],
    trusted_threshold: float | None = None,
    intruder_threshold: float | None = None,
    settings: Settings | None = None,
) -> IdentityMatch | None:
    """Busca coincidencia facial respetando aislamiento multi-tenant estricto para TRUSTED."""
    cfg = settings or get_settings()
    norm_emb = normalize_embedding_l2(embedding)
    t_thresh = float(
        trusted_threshold
        if trusted_threshold is not None
        else cfg.FACE_TRUSTED_SIMILARITY_THRESHOLD
    )
    i_thresh = float(
        intruder_threshold
        if intruder_threshold is not None
        else cfg.FACE_INTRUDER_SIMILARITY_THRESHOLD
    )

    # 1) TRUSTED: estrictamente aislado al client_id dueño de la cámara
    trusted_match = await _find_best_candidate(
        db=db,
        norm_embedding=norm_emb,
        categories=("TRUSTED",),
        scoped_client_id=client_id,
        min_similarity=t_thresh,
    )
    # 2) INTRUDER / SUSPECT: búsqueda global cross-cámara
    intruder_match = await _find_best_candidate(
        db=db,
        norm_embedding=norm_emb,
        categories=("INTRUDER", "SUSPECT"),
        scoped_client_id=None,
        min_similarity=i_thresh,
    )

    if intruder_match is not None and (
        trusted_match is None or intruder_match.similarity >= trusted_match.similarity
    ):
        return intruder_match
    return trusted_match


def _build_ai_decision_payload(
    event: Event,
    ws_outcome: str,
    threat_tags: list[str] | None = None,
    is_final: bool = False,
) -> dict[str, Any]:
    return {
        "event_id": str(event.id),
        "outcome": ws_outcome,
        "status": event.status,
        "priority": event.priority,
        "is_final": bool(is_final),
        "matched_identity_id": str(event.matched_identity_id)
        if event.matched_identity_id
        else None,
        "threat_tags": threat_tags or (event.threat_tags_json or []),
    }


async def evaluate_and_apply_event_decision(
    db: AsyncSession,
    event: Event,
    frame: EventFrame,
    face_output: FaceDetectionOutput | None = None,
    settings: Settings | None = None,
) -> dict[str, Any] | None:
    """Aplica máquina de estados de eventos conservando serie activa hasta recibir is_final."""
    cfg = settings or get_settings()
    now = datetime.now(UTC)
    already_closed = bool(event.status == "PENDING_REVIEW" or event.closed_at is not None)
    is_closing = bool(already_closed or frame.is_final or frame.sequence_number >= cfg.MAX_EVENT_FRAMES)

    if event.status in _TERMINAL_EVENT_STATUSES:
        return None

    if event.outcome in _IDENTIFIED_EVENT_OUTCOMES:
        if is_closing and event.status == "RECEIVING_FRAMES":
            event.status = "PENDING_REVIEW"
            if event.closed_at is None:
                event.closed_at = now
            ws_outcome = (
                "KNOWN_INTRUDER"
                if event.outcome == "IDENTIFIED_INTRUDER"
                else "TRUSTED_IGNORED"
            )
            return _build_ai_decision_payload(event, ws_outcome, is_final=True)
        return None

    if face_output is not None and face_output.face_detected:
        frame.face_detected = True
        frame.face_bbox_json = face_output.bbox
        frame.liveness_score = face_output.liveness_score

        if face_output.threat_tags:
            existing = set(event.threat_tags_json or [])
            existing.update(face_output.threat_tags)
            event.threat_tags_json = sorted(existing)

        if face_output.embedding:
            norm_emb = normalize_embedding_l2(face_output.embedding)
            frame.frame_embedding = norm_emb
            match = await match_identity_in_db(
                db=db,
                client_id=event.client_id,
                embedding=norm_emb,
                settings=cfg,
            )
            if match is not None and match.identity.category == "TRUSTED":
                event.matched_identity_id = match.identity.id
                event.face_similarity = round(match.similarity, 4)
                event.status = "AUTO_IGNORED_TRUSTED"
                event.outcome = "IDENTIFIED_TRUSTED"
                event.priority = "IGNORED"
                event.closed_at = now
                return _build_ai_decision_payload(event, "TRUSTED_IGNORED", is_final=True)

            if match is not None and match.identity.category in {"INTRUDER", "SUSPECT"}:
                event.matched_identity_id = match.identity.id
                event.face_similarity = round(match.similarity, 4)
                event.outcome = "IDENTIFIED_INTRUDER"
                event.priority = "CRITICAL"
                if is_closing:
                    if event.status == "RECEIVING_FRAMES":
                        event.status = "PENDING_REVIEW"
                    if event.closed_at is None:
                        event.closed_at = now
                elif event.status == "RECEIVING_FRAMES":
                    event.status = "RECEIVING_FRAMES"
                return _build_ai_decision_payload(event, "KNOWN_INTRUDER", is_final=is_closing)

            # Evitar insertar múltiples identidades UNKNOWN si un frame previo ya lo creó
            if event.outcome == "UNKNOWN_FACE":
                if is_closing and event.status == "RECEIVING_FRAMES":
                    event.status = "PENDING_REVIEW"
                    if event.closed_at is None:
                        event.closed_at = now
                    return _build_ai_decision_payload(event, "UNKNOWN_FACE", is_final=True)
                return None

            new_identity = FaceIdentity(
                client_id=event.client_id,
                category="UNKNOWN",
                display_name=None,
                embedding=norm_emb,
                reference_image_path=frame.storage_path,
                notes=f"Capturado automáticamente en evento {event.id}",
                is_active=True,
            )
            db.add(new_identity)
            await db.flush()
            event.matched_identity_id = new_identity.id
            event.outcome = "UNKNOWN_FACE"
            event.priority = "HIGH"
            if is_closing:
                if event.status == "RECEIVING_FRAMES":
                    event.status = "PENDING_REVIEW"
                if event.closed_at is None:
                    event.closed_at = now
            elif event.status == "RECEIVING_FRAMES":
                event.status = "RECEIVING_FRAMES"
            return _build_ai_decision_payload(event, "UNKNOWN_FACE", is_final=is_closing)
    else:
        if frame.face_detected is None:
            frame.face_detected = False

    # Serie aún abierta tras alcanzar ventana mínima (15s) -> escalar prioridad sin cerrarla
    if (
        not is_closing
        and frame.sequence_number >= cfg.MIN_BURST_FRAMES
        and event.outcome == "PENDING"
        and frame.person_present
    ):
        event.outcome = "NO_FACE_15S"
        event.priority = "HIGH"
        return _build_ai_decision_payload(event, "NO_FACE_15S", is_final=False)

    # Cierre definitivo al recibir is_final=True (o alcanzar MAX_EVENT_FRAMES)
    if is_closing:
        if event.status == "RECEIVING_FRAMES":
            event.status = "PENDING_REVIEW"
        if event.closed_at is None:
            event.closed_at = now
        if event.outcome == "PENDING":
            if frame.person_present:
                event.outcome = "NO_FACE_15S"
                event.priority = "HIGH"
                return _build_ai_decision_payload(event, "NO_FACE_15S", is_final=True)
            event.outcome = "EXITED_NO_FACE"
            event.priority = "LOW"
            return _build_ai_decision_payload(event, "EXITED_NO_FACE", is_final=True)
        return _build_ai_decision_payload(event, event.outcome, is_final=True)

    return None

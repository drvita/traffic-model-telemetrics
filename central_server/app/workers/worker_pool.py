from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import AsyncSessionLocal
from app.models.entities import Event, EventFrame
from app.services.redis_queue import CentralBroker
from app.services.redis_queue import broker as default_broker
from app.services.storage import InvalidFrameError, resolve_frame_file_path
from app.workers.face_pipeline import BiometricONNXPipeline
from app.workers.threat_analyzer import evaluate_and_apply_event_decision

logger = logging.getLogger("central_server.workers.pool")


async def process_face_eval_message(
    db: AsyncSession,
    message: dict[str, Any],
    pipeline: BiometricONNXPipeline,
    broker: CentralBroker,
    settings: Settings | None = None,
) -> dict[str, Any] | None:
    """Procesa un frame encolado en Redis aplicando biometría ONNX y bloqueo de concurrencia."""
    cfg = settings or get_settings()
    try:
        event_id = uuid.UUID(str(message["event_id"]))
        frame_id = uuid.UUID(str(message["frame_id"]))
    except (KeyError, ValueError):
        return None

    bind = getattr(db, "bind", None)
    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
    ev_stmt = select(Event).where(Event.id == event_id)
    if dialect_name == "postgresql":
        ev_stmt = ev_stmt.with_for_update()

    event = (await db.execute(ev_stmt)).scalar_one_or_none()
    frame = await db.get(EventFrame, frame_id)
    if event is None or frame is None:
        return None

    if event.status in {"RESOLVED", "AUTO_IGNORED_TRUSTED"} or event.outcome in {
        "IDENTIFIED_TRUSTED",
        "IDENTIFIED_INTRUDER",
    }:
        return None
    if event.status == "PENDING_REVIEW" and not pipeline.is_ready():
        return None

    face_output = None
    if pipeline.is_ready():
        try:
            frame_path = resolve_frame_file_path(cfg.STORAGE_DIR, frame.storage_path)
            face_output = pipeline.analyze_frame(frame_path.read_bytes())
        except (InvalidFrameError, OSError) as exc:
            logger.debug("No se pudo leer frame %s para análisis ONNX: %s", frame_id, exc)

    decision = await evaluate_and_apply_event_decision(
        db=db,
        event=event,
        frame=frame,
        face_output=face_output,
        settings=cfg,
    )
    await db.commit()
    if decision is not None:
        await broker.publish_operator_event("EVENT_AI_DECISION", decision)
    return decision


class RedisWorkerPool:
    """Administra entre 2 y 8 workers asíncronos consumiendo reccam:queue:face_eval."""

    def __init__(
        self,
        settings: Settings | None = None,
        broker: CentralBroker | None = None,
        pipeline: BiometricONNXPipeline | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.broker = broker or default_broker
        self.pipeline = pipeline or BiometricONNXPipeline(settings=self.settings)
        self._tasks: list[asyncio.Task[None]] = []
        self._stopping = False

    async def start(self) -> None:
        if self._tasks:
            return
        self._stopping = False
        count = self.settings.worker_count
        for idx in range(count):
            task = asyncio.create_task(self._worker_loop(idx + 1))
            self._tasks.append(task)
        logger.info("Pool Redis iniciado con %d workers.", count)

    async def stop(self) -> None:
        self._stopping = True
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    async def _worker_loop(self, worker_idx: int) -> None:
        while not self._stopping:
            try:
                message = await self.broker.dequeue_face_eval(timeout=1)
                if message is None:
                    await asyncio.sleep(0.05)
                    continue
                async with AsyncSessionLocal() as session:
                    await process_face_eval_message(
                        db=session,
                        message=message,
                        pipeline=self.pipeline,
                        broker=self.broker,
                        settings=self.settings,
                    )
            except asyncio.CancelledError:
                break
            except (SQLAlchemyError, RedisError, OSError, RuntimeError, ValueError) as exc:
                logger.warning("Error en worker #%d: %s", worker_idx, exc)
                await asyncio.sleep(0.5)

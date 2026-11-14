from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from app.core.database import get_db
from app.core.security import get_operator_from_token
from app.models.entities import Operator
from app.services.ws_manager import ws_manager

logger = logging.getLogger("central_server.api.ws")
router = APIRouter(tags=["websocket"])


async def _authenticate_ws_operator(
    websocket: WebSocket, token: str | None
) -> Operator | None:
    if not token:
        return None
    db_provider = websocket.app.dependency_overrides.get(get_db, get_db)
    db_gen = db_provider()
    try:
        db = await anext(db_gen)
        return await get_operator_from_token(token, db)
    finally:
        await db_gen.aclose()


@router.websocket("/ws/operator")
async def operator_websocket(
    websocket: WebSocket,
    token: Annotated[str | None, Query()] = None,
) -> None:
    operator = await _authenticate_ws_operator(websocket, token)
    if operator is None:
        await websocket.close(code=1008, reason="Token inválido o no proporcionado")
        return

    await ws_manager.connect(websocket)
    try:
        while True:
            msg = await websocket.receive_text()
            if msg.strip().lower() == "ping":
                await websocket.send_json({"type": "PONG"})
    except (WebSocketDisconnect, RuntimeError, OSError) as exc:
        logger.debug("Conexión WebSocket de operador finalizada: %s", exc.__class__.__name__)
    finally:
        await ws_manager.disconnect(websocket)

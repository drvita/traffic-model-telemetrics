from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

logger = logging.getLogger("central_server.services.ws_manager")


class WSConnectionManager:
    """Administra las conexiones WebSocket activas de operadores HITL."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        async with self._lock:
            self._connections.add(websocket)

    async def disconnect(self, websocket: WebSocket) -> None:
        async with self._lock:
            self._connections.discard(websocket)

    async def active_count(self) -> int:
        async with self._lock:
            return len(self._connections)

    async def broadcast_json(self, message: dict[str, Any]) -> int:
        async with self._lock:
            targets = list(self._connections)

        delivered = 0
        stale: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(message)
                delivered += 1
            except (WebSocketDisconnect, RuntimeError, OSError):
                stale.append(ws)

        if stale:
            async with self._lock:
                for ws in stale:
                    self._connections.discard(ws)
        return delivered


ws_manager = WSConnectionManager()

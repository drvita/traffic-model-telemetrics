from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from collections import deque
from typing import Any

import redis.asyncio as aioredis
from redis.exceptions import RedisError

from app.core.config import Settings, get_settings
from app.services.ws_manager import WSConnectionManager, ws_manager

logger = logging.getLogger("central_server.services.redis_queue")
_REDIS_RECOVERABLE_ERRORS = (RedisError, OSError, TimeoutError, ValueError)


class CentralBroker:
    """Orquesta cola Redis (face_eval), Pub/Sub WebSocket y estado efímero Live Relay."""

    def __init__(
        self,
        settings: Settings | None = None,
        manager: WSConnectionManager | None = None,
        redis_client: aioredis.Redis | None = None,
        force_in_memory: bool = False,
    ) -> None:
        self.settings = settings or get_settings()
        self.ws_manager = manager or ws_manager
        self._redis = redis_client
        self._force_in_memory = force_in_memory
        self._redis_lock = asyncio.Lock()

        self._mem_queue: deque[dict[str, Any]] = deque(maxlen=1000)
        self._mem_published: deque[dict[str, Any]] = deque(maxlen=500)
        self._mem_live_commands: dict[str, tuple[dict[str, Any], float]] = {}
        self._mem_live_frames: dict[str, tuple[bytes, float]] = {}

        self._pubsub_listener_active = False
        self._stopping = False
        self._listener_task: asyncio.Task[None] | None = None

    async def _get_redis(self) -> aioredis.Redis | None:
        if self._force_in_memory:
            return None
        if self._redis is not None:
            return self._redis
        async with self._redis_lock:
            if self._redis is not None:
                return self._redis
            try:
                client = aioredis.from_url(
                    self.settings.REDIS_URL, socket_connect_timeout=1.5
                )
                await client.ping()
                self._redis = client
            except _REDIS_RECOVERABLE_ERRORS as exc:
                logger.debug("Redis no disponible, usando fallback en memoria: %s", exc)
                return None
        return self._redis

    async def close(self) -> None:
        self._stopping = True
        self._pubsub_listener_active = False
        if self._listener_task is not None:
            self._listener_task.cancel()
            try:
                await self._listener_task
            except asyncio.CancelledError:
                pass
            self._listener_task = None
        if self._redis is not None:
            try:
                await self._redis.aclose()
            except _REDIS_RECOVERABLE_ERRORS as exc:
                logger.debug("Error menor cerrando conexión Redis: %s", exc)
            self._redis = None

    async def start_pubsub_listener(self) -> None:
        """Inicia suscriptor en segundo plano con reconexión automática a Redis Pub/Sub."""
        if self._force_in_memory or self._listener_task is not None:
            return
        self._stopping = False

        async def _listen() -> None:
            while not self._stopping:
                client = await self._get_redis()
                if client is None:
                    await asyncio.sleep(2.0)
                    continue
                pubsub = client.pubsub()
                try:
                    await pubsub.subscribe(self.settings.REDIS_OPERATOR_PUBSUB)
                    self._pubsub_listener_active = True
                    async for raw_msg in pubsub.listen():
                        if self._stopping:
                            break
                        if raw_msg.get("type") != "message":
                            continue
                        data = raw_msg.get("data")
                        if isinstance(data, bytes):
                            data = data.decode("utf-8", errors="ignore")
                        try:
                            parsed = json.loads(str(data))
                        except json.JSONDecodeError:
                            continue
                        await self.ws_manager.broadcast_json(parsed)
                except asyncio.CancelledError:
                    raise
                except (RedisError, OSError, RuntimeError) as exc:
                    logger.warning(
                        "Listener Pub/Sub Redis interrumpido (%s); reintentando...",
                        exc,
                    )
                    await asyncio.sleep(2.0)
                finally:
                    self._pubsub_listener_active = False
                    try:
                        await pubsub.aclose()
                    except _REDIS_RECOVERABLE_ERRORS as exc:
                        logger.debug("Error cerrando pubsub Redis: %s", exc)

        self._listener_task = asyncio.create_task(_listen())

    async def enqueue_face_eval(self, message: dict[str, Any]) -> None:
        serialized = json.dumps(message)
        client = await self._get_redis()
        if client is not None:
            try:
                await client.rpush(self.settings.REDIS_FACE_QUEUE, serialized)
                return
            except _REDIS_RECOVERABLE_ERRORS as exc:
                logger.warning("Fallback a memoria al encolar en Redis: %s", exc)
        self._mem_queue.append(message)

    async def dequeue_face_eval(self, timeout: int = 1) -> dict[str, Any] | None:
        client = await self._get_redis()
        if client is not None:
            try:
                item = await client.blpop(self.settings.REDIS_FACE_QUEUE, timeout=timeout)
                if item is not None:
                    _, raw = item
                    raw_str = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                    return json.loads(raw_str)
                return None
            except _REDIS_RECOVERABLE_ERRORS as exc:
                logger.warning("Fallback a memoria al desencolar de Redis: %s", exc)
        if self._mem_queue:
            return self._mem_queue.popleft()
        return None

    async def publish_operator_event(
        self, event_type: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        envelope = {"type": event_type, "payload": payload}
        serialized = json.dumps(envelope)

        published_to_redis = False
        client = await self._get_redis()
        if client is not None:
            try:
                await client.publish(self.settings.REDIS_OPERATOR_PUBSUB, serialized)
                published_to_redis = True
            except _REDIS_RECOVERABLE_ERRORS as exc:
                logger.warning("No se pudo publicar en Redis Pub/Sub: %s", exc)

        if self._force_in_memory or not published_to_redis:
            self._mem_published.append(envelope)

        if not (published_to_redis and self._pubsub_listener_active):
            await self.ws_manager.broadcast_json(envelope)
        return envelope

    async def set_live_command(
        self,
        device_uid: str,
        action: str,
        camera_channel: int | None = None,
        ttl_seconds: float | None = None,
    ) -> dict[str, Any]:
        cmd: dict[str, Any] = {"action": action}
        if camera_channel is not None:
            cmd["camera_channel"] = int(camera_channel)
        if ttl_seconds is not None:
            cmd["ttl_seconds"] = float(ttl_seconds)

        ttl_int = max(10, int(ttl_seconds or 60))
        key = f"reccam:live:cmd:{device_uid}"
        client = await self._get_redis()
        if client is not None:
            try:
                await client.set(key, json.dumps(cmd), ex=ttl_int)
                return cmd
            except _REDIS_RECOVERABLE_ERRORS as exc:
                logger.debug("Fallback memoria set_live_command: %s", exc)
        self._mem_live_commands[device_uid] = (cmd, time.monotonic() + ttl_int)
        return cmd

    async def pop_live_command(self, device_uid: str) -> dict[str, Any] | None:
        key = f"reccam:live:cmd:{device_uid}"
        client = await self._get_redis()
        if client is not None:
            try:
                raw = await client.getdel(key)
                if raw is None:
                    return None
                raw_str = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                return json.loads(raw_str)
            except _REDIS_RECOVERABLE_ERRORS as exc:
                logger.debug("Fallback memoria pop_live_command: %s", exc)
        item = self._mem_live_commands.pop(device_uid, None)
        if item is None:
            return None
        cmd, expires_at = item
        if time.monotonic() >= expires_at:
            return None
        return cmd

    async def set_live_frame(
        self,
        device_uid: str,
        jpeg_bytes: bytes,
        ttl_seconds: int = 10,
    ) -> None:
        key = f"reccam:live:frame:{device_uid}"
        client = await self._get_redis()
        if client is not None:
            try:
                encoded = base64.b64encode(jpeg_bytes).decode("ascii")
                await client.set(key, encoded, ex=max(1, int(ttl_seconds)))
                return
            except _REDIS_RECOVERABLE_ERRORS as exc:
                logger.debug("Fallback memoria set_live_frame: %s", exc)
        self._mem_live_frames[device_uid] = (
            jpeg_bytes,
            time.monotonic() + max(1, int(ttl_seconds)),
        )

    async def get_live_frame(self, device_uid: str) -> bytes | None:
        key = f"reccam:live:frame:{device_uid}"
        client = await self._get_redis()
        if client is not None:
            try:
                raw = await client.get(key)
                if raw is None:
                    return None
                raw_str = raw.decode("ascii") if isinstance(raw, bytes) else str(raw)
                return base64.b64decode(raw_str)
            except _REDIS_RECOVERABLE_ERRORS as exc:
                logger.debug("Fallback memoria get_live_frame: %s", exc)
        item = self._mem_live_frames.get(device_uid)
        if item is None:
            return None
        data, expires_at = item
        if time.monotonic() >= expires_at:
            self._mem_live_frames.pop(device_uid, None)
            return None
        return data

    async def clear_live_state(self, device_uid: str) -> None:
        client = await self._get_redis()
        if client is not None:
            try:
                await client.delete(
                    f"reccam:live:cmd:{device_uid}",
                    f"reccam:live:frame:{device_uid}",
                )
            except _REDIS_RECOVERABLE_ERRORS as exc:
                logger.debug("Error limpiando estado live en Redis: %s", exc)
        self._mem_live_commands.pop(device_uid, None)
        self._mem_live_frames.pop(device_uid, None)


broker = CentralBroker()

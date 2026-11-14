from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import quote

import cv2
import numpy as np
import requests

from src.config.settings import EdgeSettings, build_device_auth_headers, load_settings

logger = logging.getLogger("edge_client.transport.live_relay")

MAX_LIVE_TTL_SECONDS = 300.0
_SAFE_DEVICE_RE = re.compile(r"[^a-zA-Z0-9_-]")


class LiveStreamRelay:
    """Puente RTSP/Webcam bajo demanda: 0 tráfico en reposo, activo solo si un operador lo solicita."""

    def __init__(
        self,
        settings: Optional[EdgeSettings] = None,
        http_session: Optional[requests.Session] = None,
        frame_sink: Optional[Callable[[int, bytes], None]] = None,
        time_fn: Optional[Callable[[], float]] = None,
        default_ttl_seconds: float = 60.0,
        min_frame_interval_seconds: float = 0.2,
    ) -> None:
        self.settings = settings or load_settings()
        self.http_session = http_session or requests.Session()
        self._frame_sink = frame_sink
        self._time_fn = time_fn or time.monotonic
        self.default_ttl_seconds = float(default_ttl_seconds)
        self.min_frame_interval_seconds = float(min_frame_interval_seconds)

        self._lock = threading.Lock()
        self._http_lock = threading.Lock()
        self._active_channel: Optional[int] = None
        self._expires_at: float = 0.0
        self._last_sent_at: float = 0.0

    def _safe_device_path_segment(self) -> str:
        cleaned = _SAFE_DEVICE_RE.sub("", str(self.settings.edge_device_id))
        return quote(cleaned or "edge-device", safe="")

    def handle_command(self, command: dict[str, Any]) -> bool:
        """Procesa comandos START_LIVE / STOP_LIVE recibidos del servidor central."""
        if not isinstance(command, dict):
            return False
        action = str(command.get("action", "")).upper().strip()
        if action == "START_LIVE":
            try:
                channel = int(command.get("camera_channel", 1))
                ttl_raw = float(command.get("ttl_seconds", self.default_ttl_seconds))
            except (ValueError, TypeError):
                logger.warning("Comando START_LIVE con parámetros inválidos ignorado.")
                return False
            if channel < 1:
                logger.warning("Comando START_LIVE con canal inválido (%d) ignorado.", channel)
                return False
            ttl = max(1.0, min(MAX_LIVE_TTL_SECONDS, ttl_raw))
            with self._lock:
                self._active_channel = channel
                self._expires_at = float(self._time_fn()) + ttl
                self._last_sent_at = 0.0
            logger.info("Live relay activado bajo demanda en canal #%d (TTL %.0fs)", channel, ttl)
            return True

        if action == "STOP_LIVE":
            with self._lock:
                self._active_channel = None
                self._expires_at = 0.0
            logger.info("Live relay detenido por comando STOP_LIVE.")
            return True

        return False

    def is_active(self, channel: Optional[int] = None) -> bool:
        now = float(self._time_fn())
        with self._lock:
            if self._active_channel is None:
                return False
            if now >= self._expires_at:
                self._active_channel = None
                self._expires_at = 0.0
                return False
            if channel is not None and int(channel) != self._active_channel:
                return False
            return True

    def push_frame(self, channel: int, frame: np.ndarray) -> bool:
        """Envía un frame JPEG al relay únicamente si el canal solicitado está activo."""
        if not self.is_active(channel=channel) or frame is None or frame.size == 0:
            return False

        now = float(self._time_fn())
        with self._lock:
            if (now - self._last_sent_at) < self.min_frame_interval_seconds and self._last_sent_at > 0:
                return False
            self._last_sent_at = now

        ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
        if not ok:
            return False
        jpg_bytes = encoded.tobytes()

        if self._frame_sink is not None:
            self._frame_sink(int(channel), jpg_bytes)
            return True

        safe_dev = self._safe_device_path_segment()
        url = f"{self.settings.central_api_url}/api/v1/devices/{safe_dev}/live-frame"
        headers = build_device_auth_headers(self.settings.edge_device_id, self.settings.edge_api_key)
        try:
            with self._http_lock:
                resp = self.http_session.post(
                    url,
                    headers=headers,
                    data={"camera_channel": str(int(channel))},
                    files={"file": (f"live_ch{int(channel)}.jpg", jpg_bytes, "image/jpeg")},
                    timeout=2.0,
                )
            return resp.status_code in (200, 201, 204)
        except requests.RequestException as exc:
            logger.debug("Error enviando frame live relay: %s", exc)
            return False

    def poll_commands(self, timeout: float = 2.0) -> Optional[dict[str, Any]]:
        """Consulta ligera opcional de comandos live pendientes desde central_server."""
        safe_dev = self._safe_device_path_segment()
        url = f"{self.settings.central_api_url}/api/v1/devices/{safe_dev}/commands"
        headers = build_device_auth_headers(self.settings.edge_device_id, self.settings.edge_api_key)
        try:
            with self._http_lock:
                resp = self.http_session.get(url, headers=headers, timeout=timeout)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and data.get("action"):
                    self.handle_command(data)
                    return data
        except requests.RequestException:
            pass
        return None

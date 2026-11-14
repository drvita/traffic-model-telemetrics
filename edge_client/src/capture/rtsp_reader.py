from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Optional

import cv2
import numpy as np
import requests
from requests.auth import HTTPDigestAuth

from src.config.settings import (
    EdgeSettings,
    build_rtsp_url,
    build_snapshot_url,
    load_settings,
    mask_rtsp_url,
)

logger = logging.getLogger("edge_client.capture.rtsp_reader")


class RTSPReader:
    """Lector resiliente de substream (subtype=1) o Webcam con captura HD bajo demanda."""

    def __init__(
        self,
        channel: int = 1,
        settings: Optional[EdgeSettings] = None,
        capture_factory: Optional[Callable[[str | int], Any]] = None,
        http_session: Optional[requests.Session] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
        base_backoff: float = 1.0,
        max_backoff: float = 30.0,
    ) -> None:
        self.channel = int(channel)
        self.settings = settings or load_settings()
        self._capture_factory = capture_factory or cv2.VideoCapture
        self._http_session = http_session if http_session is not None else requests.Session()
        self._http_lock = threading.Lock()
        self._sleep_fn = sleep_fn or time.sleep
        self._base_backoff = max(0.05, float(base_backoff))
        self._max_backoff = max(self._base_backoff, float(max_backoff))

        self._cap: Any = None
        self._lock = threading.Lock()
        self._last_frame: Optional[np.ndarray] = None
        self.is_online: bool = False
        self.reconnect_attempts: int = 0

    def get_substream_source(self) -> str | int:
        if self.settings.webcam_mode:
            return self.settings.webcam_index
        return build_rtsp_url(
            channel=self.channel,
            subtype=self.settings.rtsp_subtype_substream,
            env=self._settings_env(),
        )

    def get_mainstream_source(self) -> str | int:
        if self.settings.webcam_mode:
            return self.settings.webcam_index
        return build_rtsp_url(
            channel=self.channel,
            subtype=self.settings.rtsp_subtype_mainstream,
            env=self._settings_env(),
        )

    def _settings_env(self) -> dict[str, str]:
        if self.settings.webcam_mode:
            return {"USE_WEBCAM": "true", "WEBCAM_INDEX": str(self.settings.webcam_index)}
        return {
            "RTSP_HOSTNAME": self.settings.rtsp_hostname,
            "RTSP_PORT": str(self.settings.rtsp_port),
            "RTSP_HTTP_PORT": str(self.settings.rtsp_http_port),
            "RTSP_USER": self.settings.rtsp_user,
            "RTSP_PASS": self.settings.rtsp_pass,
            "RTSP_TYPE_VIDEO": str(self.settings.rtsp_type_video),
            "RTSP_SUBTYPE_SUBSTREAM": str(self.settings.rtsp_subtype_substream),
            "RTSP_SUBTYPE_MAINSTREAM": str(self.settings.rtsp_subtype_mainstream),
            "RTSP_CAM": str(self.channel),
            "WEBCAM_INDEX": str(self.settings.webcam_index),
        }

    def open(self) -> bool:
        """Abre la fuente configurada (RTSP substream o webcam) con fallback a webcam."""
        source = self.get_substream_source()
        masked = mask_rtsp_url(source)
        with self._lock:
            self._release_locked()
            cap = self._capture_factory(source)
            if cap is not None and cap.isOpened():
                self._cap = cap
                self.is_online = True
                self.reconnect_attempts = 0
                logger.info("Canal #%d conectado a %s", self.channel, masked)
                return True

            if cap is not None:
                cap.release()

            if source != self.settings.webcam_index and self.settings.app_env in {"development", "local"}:
                logger.warning(
                    "Canal #%d no pudo abrir %s; usando fallback webcam=%s",
                    self.channel,
                    masked,
                    self.settings.webcam_index,
                )
                fallback = self._capture_factory(self.settings.webcam_index)
                if fallback is not None and fallback.isOpened():
                    self._cap = fallback
                    self.is_online = True
                    self.reconnect_attempts = 0
                    return True
                if fallback is not None:
                    fallback.release()

            self.is_online = False
            logger.warning("Canal #%d sin conexión en %s", self.channel, masked)
            return False

    def _read_locked_safe(self) -> tuple[bool, Optional[np.ndarray]]:
        with self._lock:
            if self._cap is None or not self._cap.isOpened():
                return False, None
            return self._cap.read()

    def read_frame(self, max_reconnect_attempts: int = 3) -> tuple[bool, Optional[np.ndarray]]:
        """Lee un frame del stream activo; reconecta con backoff exponencial si cae."""
        ok, frame = self._read_locked_safe()
        if ok and frame is not None:
            self.is_online = True
            self.reconnect_attempts = 0
            self._last_frame = frame
            return True, frame

        if self._cap is None or not self._cap.isOpened():
            if self.open():
                ok_init, frame_init = self._read_locked_safe()
                if ok_init and frame_init is not None:
                    self.is_online = True
                    self.reconnect_attempts = 0
                    self._last_frame = frame_init
                    return True, frame_init

        self.is_online = False
        for attempt in range(max(0, int(max_reconnect_attempts))):
            delay = min(self._max_backoff, self._base_backoff * (2 ** attempt))
            self.reconnect_attempts += 1
            logger.warning(
                "Canal #%d perdió señal; reintentando en %.2fs (intento %d/%d)",
                self.channel,
                delay,
                attempt + 1,
                max_reconnect_attempts,
            )
            self._sleep_fn(delay)
            if self.open():
                ok_retry, frame_retry = self._read_locked_safe()
                if ok_retry and frame_retry is not None:
                    self.is_online = True
                    self.reconnect_attempts = 0
                    self._last_frame = frame_retry
                    return True, frame_retry
                self.is_online = False

        return False, None

    def capture_hd_frame(self) -> Optional[np.ndarray]:
        """Captura un frame en alta resolución (snapshot.cgi / subtype=0 / webcam actual)."""
        if self.settings.webcam_mode:
            ok, frame = self._read_locked_safe()
            if ok and frame is not None:
                self._last_frame = frame
                return frame
            if self._last_frame is not None:
                return self._last_frame.copy()
            if self.open():
                ok_r, frame_r = self.read_frame(max_reconnect_attempts=1)
                if ok_r and frame_r is not None:
                    return frame_r
            return None

        snap_url = build_snapshot_url(
            channel=self.channel,
            subtype=self.settings.rtsp_subtype_mainstream,
            env=self._settings_env(),
        )
        if snap_url and self._http_session is not None:
            try:
                auth = HTTPDigestAuth(self.settings.rtsp_user, self.settings.rtsp_pass)
                with self._http_lock:
                    resp = self._http_session.get(snap_url, auth=auth, timeout=5)
                if getattr(resp, "status_code", 0) == 200 and getattr(resp, "content", b""):
                    arr = np.frombuffer(resp.content, dtype=np.uint8)
                    decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                    if decoded is not None:
                        return decoded
            except requests.RequestException as exc:
                logger.debug("Snapshot HD HTTP falló en canal #%d: %s", self.channel, exc)

        main_source = self.get_mainstream_source()
        hd_cap = self._capture_factory(main_source)
        try:
            if hd_cap is not None and hd_cap.isOpened():
                ok, frame = hd_cap.read()
                if ok and frame is not None:
                    return frame
        finally:
            if hd_cap is not None:
                hd_cap.release()

        if self._last_frame is not None:
            return self._last_frame.copy()
        return None

    def _release_locked(self) -> None:
        if self._cap is not None:
            try:
                self._cap.release()
            finally:
                self._cap = None

    def close(self) -> None:
        with self._lock:
            self._release_locked()
            self.is_online = False

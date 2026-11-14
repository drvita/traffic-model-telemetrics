from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Optional

import requests
from requests.auth import HTTPDigestAuth

from src.config.settings import EdgeSettings, build_dahua_http_base, load_settings

logger = logging.getLogger("edge_client.capture.dahua_events")

DEFAULT_EVENT_CODES = "[SmartMotionHuman,SmartMotionVehicle,VideoMotion,VideoLoss,VideoBlind,AlarmLocal]"
ACTIONABLE_CODES = {"SmartMotionHuman", "VideoMotion"}


@dataclass(frozen=True)
class DahuaEvent:
    code: str
    action: str
    index: int
    camera_channel: int
    raw: str


def parse_event_line(line: str) -> Optional[DahuaEvent]:
    """Parsea una línea del endpoint Dahua eventManager.cgi a DahuaEvent."""
    text = line.strip()
    if not text:
        return None
    if text.startswith("--") or any(
        hdr in text for hdr in ("Content-Length", "Content-Type", "Boundary")
    ):
        return None
    if "Code=" not in text or "action=" not in text:
        return None

    fields: dict[str, str] = {}
    for segment in text.split(";"):
        if "=" not in segment:
            continue
        key, value = segment.split("=", 1)
        fields[key.strip()] = value.strip()

    code = fields.get("Code", "")
    action = fields.get("action", "")
    if not code or not action:
        return None

    try:
        index = int(fields.get("index", "0"))
    except ValueError:
        index = 0

    return DahuaEvent(
        code=code,
        action=action,
        index=index,
        camera_channel=index + 1,
        raw=text,
    )


class DahuaEventSubscriber:
    """Suscriptor opcional HTTP Digest al stream /cgi-bin/eventManager.cgi de grabadores Dahua."""

    def __init__(
        self,
        settings: Optional[EdgeSettings] = None,
        on_event: Optional[Callable[[DahuaEvent], None]] = None,
        http_session: Optional[requests.Session] = None,
        codes: str = DEFAULT_EVENT_CODES,
    ) -> None:
        self.settings = settings or load_settings()
        self.on_event = on_event
        self.http_session = http_session or requests.Session()
        self.codes = codes
        self._stop_requested = False

    def build_event_url(self) -> Optional[str]:
        if self.settings.webcam_mode or not self.settings.enable_dahua_events:
            return None
        base = build_dahua_http_base(self.settings.rtsp_hostname, self.settings.rtsp_http_port)
        return f"{base}/cgi-bin/eventManager.cgi?action=attach&codes={self.codes}"

    def stop(self) -> None:
        self._stop_requested = True

    def listen_once(self, timeout: Optional[float] = 10.0) -> bool:
        """Abre una sesión stream y despacha eventos accionables; retorna False si está desactivado o falla."""
        url = self.build_event_url()
        if not url:
            logger.debug("Suscripción Dahua CGI omitida (modo webcam o deshabilitada).")
            return False

        auth = HTTPDigestAuth(self.settings.rtsp_user, self.settings.rtsp_pass)
        try:
            with self.http_session.get(url, auth=auth, stream=True, timeout=timeout) as response:
                if getattr(response, "status_code", 0) != 200:
                    logger.warning("Dahua eventManager HTTP %s", getattr(response, "status_code", "?"))
                    return False

                for raw_line in response.iter_lines():
                    if self._stop_requested:
                        break
                    if not raw_line:
                        continue
                    text = (
                        raw_line.decode("utf-8", errors="ignore")
                        if isinstance(raw_line, (bytes, bytearray))
                        else str(raw_line)
                    )
                    event = parse_event_line(text)
                    if (
                        event is not None
                        and event.action == "Start"
                        and event.code in ACTIONABLE_CODES
                        and self.on_event is not None
                    ):
                        self.on_event(event)
            return True
        except requests.RequestException as exc:
            logger.warning("Conexión perdida con eventManager Dahua: %s", exc)
            return False

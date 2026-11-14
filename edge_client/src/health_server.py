from __future__ import annotations

import hmac
import json
import logging
import os
import re
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping, Optional
from urllib.parse import parse_qs, unquote, urlparse

from src.config.settings import MODEL_NAME, is_webcam_mode, load_settings, validate_config
from src.diagnostics import (
    DiagnosticState,
    build_queue_diagnostic_payload,
    get_diagnostic_state,
    is_valid_event_uuid,
    resolve_event_snapshot_path,
    scrub_credentials,
)
from src.storage.sqlite_db import DEFAULT_DB_PATH, DEFAULT_SPOOL_DIR, get_connection
from src.transport.burst_sender import collect_device_telemetry

logger = logging.getLogger("edge_client.health")
BASE_DIR = Path(__file__).resolve().parent.parent

EDGE_MODEL_MAP: dict[str, str] = {
    "human_detect": "yolo11n.pt",
    "human_detect_dev": "yolo11s.pt",
}

_SNAPSHOT_ROUTE_RE = re.compile(r"^/api/diagnostics/events/([^/]+)/snapshot\.jpg$")


def _model_exists(filename: str) -> bool:
    return (BASE_DIR / filename).is_file() or (BASE_DIR / "models" / filename).is_file()


def _check_sqlite_ready(db_path: Path | str = DEFAULT_DB_PATH) -> bool:
    try:
        with get_connection(db_path) as conn:
            journal_mode = str(conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
            migrations_count = int(
                conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
            )
            return journal_mode == "wal" and migrations_count > 0
    except Exception:
        return False


def _parse_int_param(query: dict[str, list[str]], key: str, default: int, min_val: int, max_val: int) -> int:
    raw_list = query.get(key)
    if not raw_list:
        return default
    try:
        parsed = int(raw_list[0])
    except (ValueError, TypeError):
        return default
    return max(min_val, min(max_val, parsed))


def build_health_payload(
    env: Optional[Mapping[str, str]] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
    spool_dir: Path | str = DEFAULT_SPOOL_DIR,
    diag_state: Optional[DiagnosticState] = None,
) -> tuple[int, dict[str, Any]]:
    source_env = os.environ if env is None else env
    resolved_spool = Path(spool_dir)
    settings = load_settings(source_env)
    diag = diag_state or get_diagnostic_state()

    local_db_ok = _check_sqlite_ready(db_path)
    spool_ok = resolved_spool.exists() and os.access(resolved_spool, os.W_OK)

    services = {
        "local_db": local_db_ok,
        "spool_storage": spool_ok,
    }
    models = {
        capability: _model_exists(filename)
        for capability, filename in EDGE_MODEL_MAP.items()
    }

    webcam_mode = is_webcam_mode(source_env)
    video_source_ok = webcam_mode or validate_config(source_env)
    central_api_ok = bool(str(source_env.get("CENTRAL_API_URL", "")).strip())

    critical_env = {
        "video_source": video_source_ok,
        "webcam_fallback": webcam_mode,
        "rtsp_host": bool(str(source_env.get("RTSP_HOSTNAME", "")).strip()),
        "rtsp_user": bool(str(source_env.get("RTSP_USER", "")).strip()),
        "rtsp_pass": bool(str(source_env.get("RTSP_PASS", "")).strip()),
        "central_api_url": central_api_ok,
    }

    active_channels = [settings.rtsp_cams[0]] if webcam_mode else list(settings.rtsp_cams)
    active_model_name = settings.model_name
    active_model_ok = _model_exists(active_model_name)
    healthy = all(services.values()) and active_model_ok and video_source_ok and central_api_ok

    payload = {
        "status": healthy,
        "device_id": settings.edge_device_id,
        "mode": "webcam" if webcam_mode else "rtsp-dahua",
        "uptime_seconds": diag.uptime_seconds,
        "services": services,
        "models": models,
        "critical_env": critical_env,
        "config_summary": {
            "rtsp_host": "webcam" if webcam_mode else settings.rtsp_hostname,
            "channels": active_channels,
            "conf_threshold": settings.conf_threshold,
            "model": active_model_name,
            "burst_duration_seconds": settings.burst_duration_seconds,
            "burst_fps": settings.burst_fps,
            "central_api_url": scrub_credentials(settings.central_api_url).rstrip("/") if central_api_ok else "",
            "diagnostics_enabled": settings.diagnostics_enabled,
        },
        "cameras": diag.get_cameras_snapshot(active_channels),
        "telemetry": collect_device_telemetry(),
    }
    return (200 if healthy else 503), payload


@dataclass
class _DiagnosticsServerContext:
    env: Optional[Mapping[str, str]]
    db_path: Path | str
    spool_dir: Path | str
    suggestions_dir: Optional[Path | str]
    diag_state: DiagnosticState


class _EdgeHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        context: _DiagnosticsServerContext,
    ) -> None:
        self.context = context
        super().__init__(server_address, _HealthHandler)


class _HealthHandler(BaseHTTPRequestHandler):
    server: _EdgeHTTPServer
    timeout = 5.0

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, code: int, content_type: str, data: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _authorize_diagnostics(self) -> Optional[dict[str, Any]]:
        ctx = self.server.context
        settings = load_settings(ctx.env)
        if not settings.diagnostics_enabled:
            self._send_json(403, {"detail": "Diagnostics endpoint disabled"})
            return None
        if settings.diagnostics_token:
            provided = self.headers.get("X-Diagnostics-Token", "")
            if not hmac.compare_digest(provided.encode("utf-8"), settings.diagnostics_token.encode("utf-8")):
                self._send_json(401, {"detail": "Invalid or missing X-Diagnostics-Token"})
                return None
        return {"settings": settings}

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        ctx = self.server.context

        if path in ("/health", "/api/health"):
            code, payload = build_health_payload(
                env=ctx.env,
                db_path=ctx.db_path,
                spool_dir=ctx.spool_dir,
                diag_state=ctx.diag_state,
            )
            self._send_json(code, payload)
            return

        if path.startswith("/api/diagnostics/"):
            auth_ctx = self._authorize_diagnostics()
            if auth_ctx is None:
                return
            settings = auth_ctx["settings"]
            sugg_dir = ctx.suggestions_dir if ctx.suggestions_dir is not None else settings.suggestions_dir

            if path == "/api/diagnostics/activity":
                since_id = _parse_int_param(query, "since_id", default=0, min_val=0, max_val=10**12)
                limit = _parse_int_param(query, "limit", default=50, min_val=1, max_val=200)
                self._send_json(200, ctx.diag_state.get_activity(since_id=since_id, limit=limit))
                return

            if path == "/api/diagnostics/queue":
                limit = _parse_int_param(query, "limit", default=30, min_val=1, max_val=100)
                payload = build_queue_diagnostic_payload(
                    settings=settings,
                    db_path=ctx.db_path,
                    spool_dir=ctx.spool_dir,
                    suggestions_dir=sugg_dir,
                    limit=limit,
                    diag_state=ctx.diag_state,
                )
                self._send_json(200, payload)
                return

            snap_match = _SNAPSHOT_ROUTE_RE.match(path)
            if snap_match:
                ev_uuid = unquote(snap_match.group(1))
                if not is_valid_event_uuid(ev_uuid):
                    self._send_json(400, {"detail": "Invalid client_event_uuid"})
                    return
                snap_path = resolve_event_snapshot_path(
                    event_uuid=ev_uuid,
                    spool_dir=ctx.spool_dir,
                    suggestions_dir=sugg_dir,
                )
                if snap_path is None:
                    self._send_json(404, {"detail": "Snapshot not found"})
                    return
                try:
                    if snap_path.stat().st_size > 10 * 1024 * 1024:
                        self._send_json(413, {"detail": "Snapshot exceeds maximum allowed size"})
                        return
                    jpg_bytes = snap_path.read_bytes()
                except OSError:
                    self._send_json(404, {"detail": "Snapshot unreadable"})
                    return
                self._send_bytes(200, "image/jpeg", jpg_bytes)
                return

        self._send_json(404, {"detail": "Not Found"})

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return
    def _ignore(self) -> None:
        return


def start_health_server(
    host: str = "0.0.0.0",
    port: int | None = None,
    env: Optional[Mapping[str, str]] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
    spool_dir: Path | str = DEFAULT_SPOOL_DIR,
    suggestions_dir: Optional[Path | str] = None,
    diag_state: Optional[DiagnosticState] = None,
) -> ThreadingHTTPServer:
    resolved_port = int(os.getenv("EDGE_HEALTH_PORT", "8001")) if port is None else int(port)
    ctx = _DiagnosticsServerContext(
        env=env,
        db_path=db_path,
        spool_dir=spool_dir,
        suggestions_dir=suggestions_dir,
        diag_state=diag_state or get_diagnostic_state(),
    )
    server = _EdgeHTTPServer((host, resolved_port), ctx)
    actual_port = int(server.server_address[1])
    startup_settings = load_settings(env)
    if (
        host == "0.0.0.0"
        and startup_settings.app_env.lower() == "production"
        and startup_settings.diagnostics_enabled
        and not startup_settings.diagnostics_token
    ):
        logger.warning(
            "DIAGNOSTICS_ENABLED=true en %s:%d sin DIAGNOSTICS_TOKEN en entorno production; "
            "configure DIAGNOSTICS_TOKEN o restrinja el puerto en firewall",
            host,
            actual_port,
        )
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="edge-health-http")
    thread.start()
    logger.info("Endpoint de salud edge_client escuchando en :%d/health", actual_port)
    return server

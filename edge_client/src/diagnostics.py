from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from src.config.settings import EdgeSettings
from src.storage.sqlite_db import (
    DEFAULT_DB_PATH,
    DEFAULT_SPOOL_DIR,
    get_connection,
)

logger = logging.getLogger("edge_client.diagnostics")
_SAFE_UUID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_URL_CRED_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@\s:]+):([^/@\s]*)@")


def scrub_credentials(text: Optional[str]) -> str:
    """Enmascara credenciales embebidas tipo user:pass@ en URLs o mensajes de error."""
    if not text:
        return ""
    return _URL_CRED_RE.sub(r"\1***:***@", str(text))


def safe_diag_call(diag_state: Any, method: str, *args: Any, **kwargs: Any) -> Any:
    """Invoca un método de telemetría sin propagar fallos al pipeline principal."""
    if diag_state is None:
        return None
    fn = getattr(diag_state, method, None)
    if not callable(fn):
        return None
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        logger.debug("Fallo no crítico en diagnóstico (%s): %s", method, exc)
        return None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_valid_event_uuid(value: str) -> bool:
    """Valida que el identificador de evento contenga solo caracteres seguros."""
    return bool(value and _SAFE_UUID_RE.fullmatch(str(value)))


def _resolve_within(base_dir: Path, relative: str | Path) -> Optional[Path]:
    """Resuelve una ruta verificando estricto confinamiento bajo base_dir y cero symlinks."""
    try:
        base_resolved = base_dir.resolve()
        raw = Path(relative)
        if raw.is_symlink():
            return None
        candidate = raw if raw.is_absolute() else (base_resolved / raw)
        if candidate.is_symlink():
            return None
        resolved = candidate.resolve()
        if resolved == base_resolved or base_resolved not in resolved.parents:
            return None
        return resolved
    except (OSError, ValueError):
        return None


def resolve_event_snapshot_path(
    event_uuid: str,
    spool_dir: Path | str = DEFAULT_SPOOL_DIR,
    suggestions_dir: Optional[Path | str] = None,
) -> Optional[Path]:
    """Localiza de forma segura la primera captura JPEG disponible para un evento humano."""
    if not is_valid_event_uuid(event_uuid):
        return None

    if suggestions_dir is not None:
        sugg_base = Path(suggestions_dir)
        if sugg_base.is_dir() and not sugg_base.is_symlink():
            ev_dir = _resolve_within(sugg_base, event_uuid)
            if ev_dir is not None and ev_dir.is_dir():
                meta_path = _resolve_within(ev_dir, "meta.json")
                if meta_path is not None and meta_path.is_file():
                    try:
                        meta = json.loads(meta_path.read_text(encoding="utf-8"))
                        frames_meta = meta.get("frames", []) if isinstance(meta, dict) else []
                        if isinstance(frames_meta, list):
                            for entry in frames_meta:
                                if not isinstance(entry, dict) or entry.get("person_present") is not True:
                                    continue
                                rel_name = str(entry.get("file") or "").strip()
                                if not rel_name:
                                    continue
                                safe_person = _resolve_within(ev_dir, rel_name)
                                if (
                                    safe_person is not None
                                    and safe_person.is_file()
                                    and safe_person.suffix.lower() in {".jpg", ".jpeg"}
                                ):
                                    return safe_person
                    except (OSError, ValueError, TypeError, AttributeError):
                        pass

                primary = _resolve_within(ev_dir, "frame_01.jpg")
                if primary is not None and primary.is_file():
                    return primary
                for jpg in sorted(ev_dir.glob("frame_*.jpg")):
                    safe = _resolve_within(ev_dir, jpg.name)
                    if safe is not None and safe.is_file():
                        return safe

    spool_base = Path(spool_dir)
    if spool_base.is_dir() and not spool_base.is_symlink():
        seq_01 = _resolve_within(spool_base, f"{event_uuid}_seq01.jpg")
        if seq_01 is not None and seq_01.is_file():
            return seq_01
        for jpg in sorted(spool_base.glob(f"{event_uuid}_seq*.jpg")):
            safe = _resolve_within(spool_base, jpg.name)
            if safe is not None and safe.is_file():
                return safe

    return None


class DiagnosticState:
    """Almacén en memoria thread-safe con telemetría operativa para diagnóstico técnico."""

    def __init__(self, max_events: int = 200) -> None:
        self._lock = threading.Lock()
        self._events: deque[dict[str, Any]] = deque(maxlen=max(1, int(max_events)))
        self._seq_counter = 0
        self._started_mono = time.monotonic()
        self._cameras: dict[int, dict[str, Any]] = {}
        self._central: dict[str, Any] = {
            "url": "",
            "reachable": None,
            "last_check_at": None,
            "last_success_at": None,
            "last_status_code": None,
            "last_error": None,
        }

    @property
    def uptime_seconds(self) -> float:
        return round(max(0.0, time.monotonic() - self._started_mono), 1)

    def _append_event_locked(
        self,
        event_type: str,
        channel: Optional[int],
        summary: str,
        details: Optional[dict[str, Any]] = None,
    ) -> int:
        self._seq_counter += 1
        seq_id = self._seq_counter
        self._events.append(
            {
                "seq_id": seq_id,
                "timestamp": _utc_now_iso(),
                "type": event_type,
                "channel": channel,
                "summary": summary,
                "details": details or {},
            }
        )
        return seq_id

    def _ensure_camera_locked(self, channel: int) -> dict[str, Any]:
        ch = int(channel)
        entry = self._cameras.get(ch)
        if entry is None:
            entry = {
                "channel": ch,
                "online": False,
                "last_frame_at": None,
                "last_frame_mono": None,
                "last_motion_at": None,
                "fps_approx": 0.0,
                "_initialized": False,
            }
            self._cameras[ch] = entry
        return entry

    def init_channels(self, channels: list[int]) -> None:
        with self._lock:
            for ch in channels:
                self._ensure_camera_locked(int(ch))

    def record_camera_frame(self, channel: int) -> None:
        now_iso = _utc_now_iso()
        now_mono = time.monotonic()
        with self._lock:
            cam = self._ensure_camera_locked(channel)
            was_online = bool(cam["online"])
            prev_mono = cam["last_frame_mono"]
            if prev_mono is not None:
                dt = now_mono - float(prev_mono)
                if 0.005 <= dt <= 5.0:
                    inst_fps = 1.0 / dt
                    prev_fps = float(cam["fps_approx"])
                    cam["fps_approx"] = round(
                        inst_fps if prev_fps <= 0 else (prev_fps * 0.7 + inst_fps * 0.3),
                        1,
                    )
            cam["online"] = True
            cam["last_frame_at"] = now_iso
            cam["last_frame_mono"] = now_mono
            if not was_online:
                cam["_initialized"] = True
                self._append_event_locked(
                    event_type="CAMERA_STATUS",
                    channel=int(channel),
                    summary=f"cam_{int(channel)}, online",
                    details={"online": True},
                )

    def record_camera_offline(self, channel: int) -> None:
        with self._lock:
            cam = self._ensure_camera_locked(channel)
            was_online = bool(cam["online"])
            initialized = bool(cam["_initialized"])
            cam["online"] = False
            cam["fps_approx"] = 0.0
            if was_online or not initialized:
                cam["_initialized"] = True
                self._append_event_locked(
                    event_type="CAMERA_STATUS",
                    channel=int(channel),
                    summary=f"cam_{int(channel)}, offline (reconnecting)",
                    details={"online": False},
                )

    def record_motion(self, channel: int, area_px: float = 0.0) -> int:
        now_iso = _utc_now_iso()
        try:
            area_val = float(area_px)
            safe_area = int(area_val) if math.isfinite(area_val) else 0
        except (TypeError, ValueError):
            safe_area = 0
        with self._lock:
            cam = self._ensure_camera_locked(channel)
            cam["last_motion_at"] = now_iso
            return self._append_event_locked(
                event_type="MOTION_DETECTED",
                channel=int(channel),
                summary=f"cam_{int(channel)}, mov detect (validando YOLO)",
                details={"area_px": safe_area},
            )

    def record_yolo_no_human(
        self,
        channel: int,
        discarded_classes: Optional[set[str] | list[str]] = None,
    ) -> int:
        classes = sorted({str(c).strip().lower() for c in (discarded_classes or []) if str(c).strip()})
        suffix = f" ({', '.join(classes)})" if classes else ""
        with self._lock:
            return self._append_event_locked(
                event_type="YOLO_NO_HUMAN",
                channel=int(channel),
                summary=f"cam_{int(channel)}, mov detect, no human{suffix}",
                details={"discarded_classes": classes},
            )

    def record_human_detected(
        self,
        channel: int,
        confidence: float,
        bbox: list[int],
        client_event_uuid: str,
    ) -> int:
        try:
            conf_raw = float(confidence)
            conf_val = conf_raw if math.isfinite(conf_raw) else 0.0
        except (TypeError, ValueError):
            conf_val = 0.0
        pct = max(0, min(100, round(conf_val * 100)))
        safe_uuid = str(client_event_uuid)
        snapshot_url = (
            f"/api/diagnostics/events/{safe_uuid}/snapshot.jpg"
            if is_valid_event_uuid(safe_uuid)
            else None
        )
        with self._lock:
            return self._append_event_locked(
                event_type="HUMAN_DETECTED",
                channel=int(channel),
                summary=f"cam_{int(channel)}, human detect {pct}%",
                details={
                    "confidence": round(conf_val, 4),
                    "bbox": [int(v) for v in (bbox or [])],
                    "client_event_uuid": safe_uuid,
                    "snapshot_url": snapshot_url,
                },
            )

    def record_burst_completed(
        self,
        channel: int,
        client_event_uuid: str,
        frames_sent: int,
        frames_queued: int,
        early_exit: bool,
    ) -> int:
        with self._lock:
            return self._append_event_locked(
                event_type="BURST_COMPLETED",
                channel=int(channel),
                summary=(
                    f"cam_{int(channel)}, burst 15s ok "
                    f"(sent={int(frames_sent)}, queued={int(frames_queued)}, early_exit={bool(early_exit)})"
                ),
                details={
                    "client_event_uuid": str(client_event_uuid),
                    "frames_sent": int(frames_sent),
                    "frames_queued": int(frames_queued),
                    "early_exit": bool(early_exit),
                },
            )

    def record_central_result(
        self,
        url: str,
        reachable: bool,
        status_code: Optional[int] = None,
        error: Optional[str] = None,
        events_synced: int = 0,
        frames_synced: int = 0,
    ) -> Optional[int]:
        now_iso = _utc_now_iso()
        safe_url = scrub_credentials(str(url or "")).rstrip("/")
        safe_error = scrub_credentials(str(error))[:220] if error else None
        with self._lock:
            prev_reachable = self._central["reachable"]
            prev_error = self._central["last_error"]
            self._central["url"] = safe_url
            self._central["reachable"] = bool(reachable)
            self._central["last_check_at"] = now_iso
            self._central["last_status_code"] = status_code
            self._central["last_error"] = None if reachable else safe_error
            if reachable:
                self._central["last_success_at"] = now_iso

            should_log = (
                events_synced > 0
                or frames_synced > 0
                or prev_reachable != reachable
                or prev_reachable is None
                or (not reachable and prev_error != safe_error)
            )
            if not should_log:
                return None

            if reachable:
                summary = f"central, sync ok (events={int(events_synced)}, frames={int(frames_synced)})"
            else:
                code_txt = f"HTTP {status_code}" if status_code is not None else "sin conexion"
                summary = f"central, error {code_txt} ({safe_error or 'unreachable'})"

            return self._append_event_locked(
                event_type="CENTRAL_SYNC",
                channel=None,
                summary=summary,
                details={
                    "reachable": bool(reachable),
                    "status_code": status_code,
                    "error": safe_error,
                    "events_synced": int(events_synced),
                    "frames_synced": int(frames_synced),
                },
            )

    def get_activity(self, since_id: int = 0, limit: int = 50) -> dict[str, Any]:
        bounded_limit = max(1, min(200, int(limit)))
        min_seq = max(0, int(since_id))
        with self._lock:
            items = [ev for ev in self._events if int(ev["seq_id"]) > min_seq]
            if len(items) > bounded_limit:
                items = items[-bounded_limit:]
            return {
                "latest_seq_id": self._seq_counter,
                "items": list(items),
            }

    def get_cameras_snapshot(self, configured_channels: list[int]) -> list[dict[str, Any]]:
        with self._lock:
            result: list[dict[str, Any]] = []
            seen: set[int] = set()
            for ch in configured_channels:
                cam = self._ensure_camera_locked(int(ch))
                seen.add(int(ch))
                result.append(
                    {
                        "channel": int(cam["channel"]),
                        "online": bool(cam["online"]),
                        "last_frame_at": cam["last_frame_at"],
                        "last_motion_at": cam["last_motion_at"],
                        "fps_approx": float(cam["fps_approx"]),
                    }
                )
            for ch in sorted(self._cameras):
                if ch in seen:
                    continue
                cam = self._cameras[ch]
                result.append(
                    {
                        "channel": int(cam["channel"]),
                        "online": bool(cam["online"]),
                        "last_frame_at": cam["last_frame_at"],
                        "last_motion_at": cam["last_motion_at"],
                        "fps_approx": float(cam["fps_approx"]),
                    }
                )
            return result

    def get_central_snapshot(self, default_url: str = "") -> dict[str, Any]:
        with self._lock:
            snap = dict(self._central)
            if not snap["url"] and default_url:
                snap["url"] = scrub_credentials(str(default_url)).rstrip("/")
            return snap


_GLOBAL_DIAG_LOCK = threading.Lock()
_GLOBAL_DIAG_STATE = DiagnosticState()


def get_diagnostic_state() -> DiagnosticState:
    return _GLOBAL_DIAG_STATE


def reset_diagnostic_state() -> DiagnosticState:
    global _GLOBAL_DIAG_STATE
    with _GLOBAL_DIAG_LOCK:
        _GLOBAL_DIAG_STATE = DiagnosticState()
        return _GLOBAL_DIAG_STATE


def build_queue_diagnostic_payload(
    settings: EdgeSettings,
    db_path: Path | str = DEFAULT_DB_PATH,
    spool_dir: Path | str = DEFAULT_SPOOL_DIR,
    suggestions_dir: Optional[Path | str] = None,
    limit: int = 30,
    diag_state: Optional[DiagnosticState] = None,
) -> dict[str, Any]:
    """Construye el reporte operativo de enlace a central_server y cola pendiente SQLite."""
    diag = diag_state or get_diagnostic_state()
    bounded_limit = max(1, min(100, int(limit)))
    resolved_spool = Path(spool_dir)
    resolved_suggestions = Path(suggestions_dir) if suggestions_dir is not None else settings.suggestions_dir

    spool_bytes = 0
    if resolved_spool.is_dir() and not resolved_spool.is_symlink():
        for jpg in resolved_spool.iterdir():
            if jpg.is_file() and not jpg.is_symlink() and jpg.suffix.lower() == ".jpg":
                try:
                    spool_bytes += jpg.stat().st_size
                except OSError:
                    continue

    status_counts = {
        "PENDING_CREATE": 0,
        "SYNCED_EVENT": 0,
        "FAILED_PERMANENT": 0,
        "COMPLETED": 0,
        "EXPIRED": 0,
    }
    pending_frames = 0
    events_out: list[dict[str, Any]] = []

    db_file = Path(db_path)
    raw_rows: list[Any] = []
    if db_file.is_file() and not db_file.is_symlink():
        try:
            with get_connection(db_file) as conn:
                tables = {
                    str(r["name"])
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if "pending_events" in tables:
                    for row in conn.execute(
                        "SELECT status, COUNT(*) AS cnt FROM pending_events GROUP BY status"
                    ).fetchall():
                        st = str(row["status"])
                        status_counts[st] = int(row["cnt"])

                    if "pending_frames" in tables:
                        fr_row = conn.execute(
                            "SELECT COUNT(*) AS cnt FROM pending_frames WHERE status = 'PENDING'"
                        ).fetchone()
                        pending_frames = int(fr_row["cnt"]) if fr_row else 0

                    raw_rows = conn.execute(
                        """
                        SELECT
                            pe.client_event_uuid,
                            pe.camera_channel,
                            pe.confidence,
                            pe.model_name,
                            pe.status,
                            pe.retry_count,
                            pe.last_error,
                            pe.detected_at,
                            pe.remote_event_id,
                            COALESCE(COUNT(pf.id), 0) AS frames_total,
                            COALESCE(SUM(CASE WHEN pf.status = 'PENDING' THEN 1 ELSE 0 END), 0) AS frames_pending
                        FROM pending_events pe
                        LEFT JOIN pending_frames pf ON pf.client_event_uuid = pe.client_event_uuid
                        GROUP BY pe.client_event_uuid
                        ORDER BY
                            CASE WHEN pe.status IN ('PENDING_CREATE', 'SYNCED_EVENT', 'FAILED_PERMANENT') THEN 0 ELSE 1 END ASC,
                            pe.created_at DESC
                        LIMIT ?
                        """,
                        (bounded_limit,),
                    ).fetchall()
        except Exception:
            raw_rows = []

    for row in raw_rows:
        ev_uuid = str(row["client_event_uuid"])
        snap_path = resolve_event_snapshot_path(
            event_uuid=ev_uuid,
            spool_dir=resolved_spool,
            suggestions_dir=resolved_suggestions,
        )
        has_snap = snap_path is not None
        raw_err = row["last_error"]
        safe_err = scrub_credentials(str(raw_err)) if raw_err else None
        events_out.append(
            {
                "client_event_uuid": ev_uuid,
                "camera_channel": int(row["camera_channel"]),
                "confidence": round(float(row["confidence"]), 4),
                "model_name": str(row["model_name"]),
                "status": str(row["status"]),
                "retry_count": int(row["retry_count"]),
                "last_error": safe_err,
                "frames_total": int(row["frames_total"]),
                "frames_pending": int(row["frames_pending"]),
                "detected_at": str(row["detected_at"]),
                "remote_event_id": row["remote_event_id"],
                "has_snapshot": has_snap,
                "snapshot_url": (
                    f"/api/diagnostics/events/{ev_uuid}/snapshot.jpg"
                    if has_snap and is_valid_event_uuid(ev_uuid)
                    else None
                ),
            }
        )

    return {
        "central": diag.get_central_snapshot(default_url=settings.central_api_url),
        "queue_summary": {
            "pending_create": status_counts.get("PENDING_CREATE", 0),
            "synced_event": status_counts.get("SYNCED_EVENT", 0),
            "failed": status_counts.get("FAILED_PERMANENT", 0),
            "completed": status_counts.get("COMPLETED", 0),
            "expired": status_counts.get("EXPIRED", 0),
            "pending_frames": pending_frames,
            "spool_size_mb": round(spool_bytes / (1024 * 1024), 3),
            "max_spool_size_mb": round(float(settings.max_spool_size_mb), 2),
        },
        "events": events_out,
    }

from __future__ import annotations

import json
import logging
import re
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

import cv2
import numpy as np
import requests

from src.config.settings import EdgeSettings, build_device_auth_headers, load_settings
from src.diagnostics import DiagnosticState, get_diagnostic_state, safe_diag_call
from src.storage.sqlite_db import (
    DEFAULT_DB_PATH,
    DEFAULT_SPOOL_DIR,
    enqueue_event,
    enqueue_frame,
    get_connection,
    get_unsynced_events,
    get_unsynced_frames,
    mark_event_failed,
    mark_event_synced,
    mark_frame_evicted_by_path,
    mark_frame_failed,
    mark_frame_sent_and_cleanup,
)
from src.vision.yolo_worker import HumanDetectionResult

logger = logging.getLogger("edge_client.transport.offline_queue")

_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9_-]")


def _safe_identifier(value: str) -> str:
    cleaned = _SAFE_ID_RE.sub("", str(value))
    return cleaned or "unknown-event"


def _resolve_within(base_dir: Path, relative: str | Path) -> Path:
    base_resolved = base_dir.resolve()
    candidate = Path(relative)
    target = candidate.resolve() if candidate.is_absolute() else (base_resolved / candidate).resolve()
    if base_resolved not in target.parents and target != base_resolved:
        raise ValueError(f"Ruta fuera de directorio permitido: {target}")
    return target


class OfflineQueueManager:
    """Gestiona la cola SQLite WAL, el spool JPEG con cuota FIFO y la sincronización con central_server."""

    def __init__(
        self,
        settings: Optional[EdgeSettings] = None,
        db_path: Path | str = DEFAULT_DB_PATH,
        spool_dir: Path | str = DEFAULT_SPOOL_DIR,
        suggestions_dir: Optional[Path | str] = None,
        http_session: Optional[requests.Session] = None,
        max_suggestion_events: int = 30,
        diag_state: Optional[DiagnosticState] = None,
    ) -> None:
        self.settings = settings or load_settings()
        self.db_path = Path(db_path)
        self.spool_dir = Path(spool_dir)
        self.spool_dir.mkdir(parents=True, exist_ok=True)
        self.suggestions_dir = Path(suggestions_dir) if suggestions_dir else self.settings.suggestions_dir
        self.http_session = http_session or requests.Session()
        self.max_suggestion_events = max(1, int(max_suggestion_events))
        self.diag_state = diag_state or get_diagnostic_state()
        self._http_lock = threading.Lock()
        self._active_lock = threading.Lock()
        self._spool_lock = threading.Lock()
        self._active_events: set[str] = set()

    def _auth_headers(self) -> dict[str, str]:
        return build_device_auth_headers(self.settings.edge_device_id, self.settings.edge_api_key)

    def mark_in_flight(self, client_event_uuid: str) -> None:
        safe_uuid = _safe_identifier(client_event_uuid)
        with self._active_lock:
            self._active_events.add(safe_uuid)

    def unmark_in_flight(self, client_event_uuid: str) -> None:
        safe_uuid = _safe_identifier(client_event_uuid)
        with self._active_lock:
            self._active_events.discard(safe_uuid)

    def is_in_flight(self, client_event_uuid: str) -> bool:
        safe_uuid = _safe_identifier(client_event_uuid)
        with self._active_lock:
            return safe_uuid in self._active_events

    def _active_snapshot(self) -> set[str]:
        with self._active_lock:
            return set(self._active_events)

    def enqueue_detection(self, detection: HumanDetectionResult) -> str:
        """Persiste localmente un evento humano antes de intentar subirlo."""
        safe_uuid = _safe_identifier(detection.client_event_uuid)
        enqueue_event(
            client_event_uuid=safe_uuid,
            device_id=self.settings.edge_device_id,
            camera_channel=detection.channel,
            detected_at=detection.detected_at,
            confidence=detection.confidence,
            bbox=detection.bbox,
            model_name=detection.model_name,
            db_path=self.db_path,
        )
        if self.settings.save_local_suggestions:
            self._init_suggestion_metadata(detection, safe_uuid)
        return safe_uuid

    def _init_suggestion_metadata(self, detection: HumanDetectionResult, safe_uuid: str) -> None:
        try:
            self.suggestions_dir.mkdir(parents=True, exist_ok=True)
            event_dir = _resolve_within(self.suggestions_dir, safe_uuid)
            event_dir.mkdir(parents=True, exist_ok=True)
            meta_path = event_dir / "meta.json"
            payload = {
                "client_event_uuid": safe_uuid,
                "device_id": self.settings.edge_device_id,
                "camera_channel": int(detection.channel),
                "detected_at": detection.detected_at,
                "confidence": round(float(detection.confidence), 4),
                "bbox": list(detection.bbox),
                "model": detection.model_name,
                "frames": [],
            }
            meta_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            self._prune_old_suggestions()
        except Exception as exc:
            logger.debug("No se pudo guardar metadata de sugerencia local: %s", exc)

    def _prune_old_suggestions(self) -> None:
        if not self.suggestions_dir.exists():
            return
        dirs = [p for p in self.suggestions_dir.iterdir() if p.is_dir() and not p.is_symlink()]
        if len(dirs) <= self.max_suggestion_events:
            return
        dirs.sort(key=lambda p: p.stat().st_mtime)
        for old_dir in dirs[: len(dirs) - self.max_suggestion_events]:
            shutil.rmtree(old_dir, ignore_errors=True)

    def _record_suggestion_frame(
        self,
        safe_uuid: str,
        sequence_number: int,
        jpg_bytes: bytes,
        captured_at: str,
        person_present: bool,
        is_final: bool,
        bbox: Optional[list[int]] = None,
        confidence: Optional[float] = None,
    ) -> None:
        if not self.settings.save_local_suggestions:
            return
        try:
            self.suggestions_dir.mkdir(parents=True, exist_ok=True)
            event_dir = _resolve_within(self.suggestions_dir, safe_uuid)
            event_dir.mkdir(parents=True, exist_ok=True)
            frame_name = f"frame_{int(sequence_number):02d}.jpg"
            (event_dir / frame_name).write_bytes(jpg_bytes)

            meta_path = event_dir / "meta.json"
            if meta_path.is_file():
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            else:
                meta = {"client_event_uuid": safe_uuid, "frames": []}
            frames_meta = [f for f in meta.get("frames", []) if f.get("sequence_number") != sequence_number]
            frames_meta.append(
                {
                    "sequence_number": int(sequence_number),
                    "file": frame_name,
                    "captured_at": captured_at,
                    "person_present": bool(person_present),
                    "is_first": bool(int(sequence_number) == 1),
                    "is_final": bool(is_final),
                    "bbox": bbox,
                    "confidence": round(float(confidence), 4) if confidence is not None else None,
                }
            )
            frames_meta.sort(key=lambda f: f["sequence_number"])
            meta["frames"] = frames_meta
            meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.debug("No se pudo guardar frame de sugerencia local: %s", exc)

    def _enforce_spool_quota_locked(self, max_bytes: Optional[int] = None) -> int:
        if not self.spool_dir.exists():
            return 0
        limit = (
            int(max_bytes)
            if max_bytes is not None
            else int(self.settings.max_spool_size_mb * 1024 * 1024)
        )
        if limit <= 0:
            return 0

        entries: list[tuple[Path, int, float]] = []
        try:
            dir_items = list(self.spool_dir.iterdir())
        except OSError:
            return 0
        for p in dir_items:
            try:
                if p.is_file() and not p.is_symlink() and p.suffix.lower() == ".jpg":
                    st = p.stat()
                    entries.append((p, int(st.st_size), float(st.st_mtime)))
            except OSError:
                continue

        total_size = sum(size for _, size, _ in entries)
        if total_size <= limit:
            return 0

        active = self._active_snapshot()
        entries.sort(key=lambda item: item[2])
        removed = 0
        for candidate, size, _ in entries:
            if total_size <= limit:
                break
            if any(candidate.name.startswith(f"{uid}_") for uid in active):
                continue
            try:
                candidate.unlink(missing_ok=True)
                mark_frame_evicted_by_path(str(candidate), db_path=self.db_path)
                total_size -= size
                removed += 1
            except OSError:
                continue
        return removed

    def enforce_spool_quota(self, max_bytes: Optional[int] = None) -> int:
        """Aplica política FIFO eliminando los JPEG más antiguos y actualizando SQLite."""
        with self._spool_lock:
            return self._enforce_spool_quota_locked(max_bytes=max_bytes)

    def save_and_enqueue_frame(
        self,
        client_event_uuid: str,
        sequence_number: int,
        frame: np.ndarray,
        captured_at: Optional[str] = None,
        person_present: bool = True,
        is_final: bool = False,
        bbox: Optional[list[int]] = None,
        confidence: Optional[float] = None,
    ) -> tuple[int, Path]:
        """Codifica el frame HD a JPEG, lo guarda en el spool y registra la fila en SQLite."""
        safe_uuid = _safe_identifier(client_event_uuid)
        seq = int(sequence_number)
        ts = captured_at or datetime.now(timezone.utc).isoformat()

        ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
        if not ok:
            raise ValueError("No se pudo codificar frame a JPEG")
        jpg_bytes = encoded.tobytes()

        with self._spool_lock:
            self.spool_dir.mkdir(parents=True, exist_ok=True)
            self._enforce_spool_quota_locked()
            filename = f"{safe_uuid}_seq{seq:02d}.jpg"
            file_path = _resolve_within(self.spool_dir, filename)
            file_path.write_bytes(jpg_bytes)

        enqueue_frame(
            client_event_uuid=safe_uuid,
            sequence_number=seq,
            local_file_path=str(file_path),
            captured_at=ts,
            person_present=person_present,
            is_final=is_final,
            db_path=self.db_path,
        )
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT id FROM pending_frames WHERE client_event_uuid = ? AND sequence_number = ?",
                (safe_uuid, seq),
            ).fetchone()
            frame_id = int(row["id"])

        self._record_suggestion_frame(
            safe_uuid=safe_uuid,
            sequence_number=seq,
            jpg_bytes=jpg_bytes,
            captured_at=ts,
            person_present=person_present,
            is_final=is_final,
            bbox=bbox,
            confidence=confidence,
        )
        return frame_id, file_path

    def post_event(self, payload: dict[str, Any], timeout: float = 5.0) -> str:
        url = f"{self.settings.central_api_url}/api/v1/events"
        try:
            with self._http_lock:
                response = self.http_session.post(
                    url,
                    headers=self._auth_headers(),
                    json=payload,
                    timeout=timeout,
                )
        except requests.RequestException as exc:
            safe_diag_call(
                self.diag_state,
                "record_central_result",
                url=self.settings.central_api_url,
                reachable=False,
                status_code=None,
                error=str(exc),
            )
            raise
        if response.status_code not in (200, 201):
            err_msg = f"HTTP {response.status_code}: {getattr(response, 'text', '')[:200]}"
            safe_diag_call(
                self.diag_state,
                "record_central_result",
                url=self.settings.central_api_url,
                reachable=False,
                status_code=response.status_code,
                error=err_msg,
            )
            raise RuntimeError(err_msg)
        data = response.json()
        raw_id = str(data.get("event_id") or data.get("id") or "")
        safe_remote_id = _safe_identifier(raw_id) if raw_id else ""
        if not raw_id or safe_remote_id != raw_id:
            raise RuntimeError("Respuesta con event_id inválido desde central_server")
        safe_diag_call(
            self.diag_state,
            "record_central_result",
            url=self.settings.central_api_url,
            reachable=True,
            status_code=response.status_code,
        )
        return safe_remote_id

    def post_frame(
        self,
        remote_event_id: str,
        sequence_number: int,
        file_path: Path,
        captured_at: str,
        person_present: bool,
        is_final: bool,
        timeout: float = 8.0,
    ) -> None:
        safe_remote = quote(_safe_identifier(remote_event_id), safe="")
        resolved_path = _resolve_within(self.spool_dir, file_path)
        if resolved_path.is_symlink():
            raise ValueError(f"Symlink no permitido en spool: {resolved_path}")
        url = f"{self.settings.central_api_url}/api/v1/events/{safe_remote}/frames"
        jpg_bytes = resolved_path.read_bytes()
        files = {"file": (resolved_path.name, jpg_bytes, "image/jpeg")}
        form_data = {
            "sequence_number": str(int(sequence_number)),
            "captured_at": captured_at,
            "person_present": "true" if person_present else "false",
            "is_first": "true" if int(sequence_number) == 1 else "false",
            "is_final": "true" if is_final else "false",
        }
        with self._http_lock:
            response = self.http_session.post(
                url,
                headers=self._auth_headers(),
                data=form_data,
                files=files,
                timeout=timeout,
            )
        if response.status_code not in (200, 201):
            raise RuntimeError(f"HTTP {response.status_code}: {getattr(response, 'text', '')[:200]}")

    def sync_pending(self, event_limit: int = 20, frame_limit: int = 50) -> dict[str, int]:
        """Sincroniza eventos y frames pendientes desde SQLite omitiendo eventos activos en vuelo."""
        stats = {"events_synced": 0, "frames_synced": 0, "errors": 0}
        active = self._active_snapshot()

        for ev in get_unsynced_events(limit=event_limit, db_path=self.db_path):
            uuid_str = ev["client_event_uuid"]
            if uuid_str in active or self.is_in_flight(uuid_str):
                continue
            payload = {
                "client_event_uuid": uuid_str,
                "device_id": ev["device_id"],
                "camera_channel": int(ev["camera_channel"]),
                "detected_at": ev["detected_at"],
                "confidence": float(ev["confidence"]),
                "bbox": json.loads(ev["bbox_json"]),
                "model": ev["model_name"],
            }
            try:
                remote_id = self.post_event(payload)
                mark_event_synced(uuid_str, remote_id, db_path=self.db_path)
                stats["events_synced"] += 1
            except Exception as exc:
                mark_event_failed(uuid_str, str(exc), db_path=self.db_path)
                stats["errors"] += 1

        active = self._active_snapshot()
        for frame_row in get_unsynced_frames(limit=frame_limit, db_path=self.db_path):
            uuid_str = str(frame_row["client_event_uuid"])
            if uuid_str in active or self.is_in_flight(uuid_str):
                continue
            frame_id = int(frame_row["id"])
            raw_path = Path(frame_row["local_file_path"])
            try:
                resolved = _resolve_within(self.spool_dir, raw_path)
            except ValueError:
                mark_frame_failed(frame_id, "spool_path_outside_allowed_dir", db_path=self.db_path)
                stats["errors"] += 1
                continue
            if resolved.is_symlink() or not resolved.is_file():
                mark_frame_failed(frame_id, "spool_file_missing", db_path=self.db_path)
                stats["errors"] += 1
                continue
            try:
                self.post_frame(
                    remote_event_id=str(frame_row["remote_event_id"]),
                    sequence_number=int(frame_row["sequence_number"]),
                    file_path=resolved,
                    captured_at=str(frame_row["captured_at"]),
                    person_present=bool(frame_row["person_present"]),
                    is_final=bool(frame_row["is_final"]),
                )
                mark_frame_sent_and_cleanup(
                    frame_id,
                    remove_file=True,
                    db_path=self.db_path,
                    spool_dir=self.spool_dir,
                )
                stats["frames_synced"] += 1
            except Exception as exc:
                mark_frame_failed(frame_id, str(exc), db_path=self.db_path)
                stats["errors"] += 1

        if stats["events_synced"] > 0 or stats["frames_synced"] > 0:
            safe_diag_call(
                self.diag_state,
                "record_central_result",
                url=self.settings.central_api_url,
                reachable=True,
                status_code=200,
                events_synced=stats["events_synced"],
                frames_synced=stats["frames_synced"],
            )
        return stats

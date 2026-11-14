from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

BASE_DIR = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = Path(os.getenv("EDGE_SQLITE_PATH", BASE_DIR / "data" / "edge_buffer.db"))
DEFAULT_SPOOL_DIR = Path(os.getenv("EDGE_SPOOL_DIR", BASE_DIR / "data" / "spool" / "frames"))

MIGRATIONS: list[tuple[int, str, str]] = [
    (
        1,
        "initial_resilient_spool_schema",
        """
        CREATE TABLE IF NOT EXISTS pending_events (
            client_event_uuid TEXT PRIMARY KEY,
            device_id TEXT NOT NULL,
            camera_channel INTEGER NOT NULL,
            detected_at TEXT NOT NULL,
            confidence REAL NOT NULL,
            bbox_json TEXT NOT NULL,
            model_name TEXT NOT NULL,
            remote_event_id TEXT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING_CREATE',
            retry_count INTEGER NOT NULL DEFAULT 0,
            next_retry_at TEXT NULL,
            last_error TEXT NULL,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS ix_pending_events_status_retry
            ON pending_events (status, next_retry_at);

        CREATE TABLE IF NOT EXISTS pending_frames (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_event_uuid TEXT NOT NULL REFERENCES pending_events(client_event_uuid) ON DELETE CASCADE,
            sequence_number INTEGER NOT NULL,
            local_file_path TEXT NOT NULL,
            captured_at TEXT NOT NULL,
            person_present INTEGER NOT NULL DEFAULT 1,
            is_final INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'PENDING',
            retry_count INTEGER NOT NULL DEFAULT 0,
            next_retry_at TEXT NULL,
            last_error TEXT NULL,
            sent_at TEXT NULL,
            UNIQUE(client_event_uuid, sequence_number)
        );

        CREATE INDEX IF NOT EXISTS ix_pending_frames_status_retry
            ON pending_frames (status, next_retry_at);

        CREATE TABLE IF NOT EXISTS device_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """,
    ),
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def get_connection(db_path: Path | str = DEFAULT_DB_PATH) -> Iterator[sqlite3.Connection]:
    """Abre y cierra determinísticamente una conexión SQLite configurada para WAL."""
    resolved = Path(db_path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(resolved), timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def run_edge_migrations(db_path: Path | str = DEFAULT_DB_PATH) -> list[int]:
    """Aplica todas las migraciones locales pendientes de forma idempotente."""
    applied: list[int] = []
    with get_connection(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            );
            """
        )
        rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
        existing_versions = {int(r["version"]) for r in rows}

        for version, name, sql in MIGRATIONS:
            if version in existing_versions:
                continue
            conn.executescript(sql)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                (version, name, _utc_now_iso()),
            )
            applied.append(version)
        conn.commit()
    return applied


def set_state(key: str, value: str, db_path: Path | str = DEFAULT_DB_PATH) -> None:
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO device_state (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, _utc_now_iso()),
        )
        conn.commit()


def get_state(key: str, db_path: Path | str = DEFAULT_DB_PATH) -> Optional[str]:
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT value FROM device_state WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else None


def enqueue_event(
    client_event_uuid: str,
    device_id: str,
    camera_channel: int,
    detected_at: str,
    confidence: float,
    bbox: list[float] | list[int],
    model_name: str = "yolo11n",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Registra un evento humano localmente antes de intentar enviarlo al servidor central."""
    now = _utc_now_iso()
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO pending_events (
                client_event_uuid, device_id, camera_channel, detected_at,
                confidence, bbox_json, model_name, status, retry_count, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING_CREATE', 0, ?)
            ON CONFLICT(client_event_uuid) DO NOTHING
            """,
            (
                client_event_uuid,
                device_id,
                int(camera_channel),
                detected_at,
                float(confidence),
                json.dumps(bbox),
                model_name,
                now,
            ),
        )
        conn.commit()


def enqueue_frame(
    client_event_uuid: str,
    sequence_number: int,
    local_file_path: str,
    captured_at: str,
    person_present: bool = True,
    is_final: bool = False,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Encola un frame JPEG guardado en spool para envío garantizado hacia central_server."""
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO pending_frames (
                client_event_uuid, sequence_number, local_file_path,
                captured_at, person_present, is_final, status, retry_count
            )
            VALUES (?, ?, ?, ?, ?, ?, 'PENDING', 0)
            ON CONFLICT(client_event_uuid, sequence_number) DO NOTHING
            """,
            (
                client_event_uuid,
                int(sequence_number),
                local_file_path,
                captured_at,
                1 if person_present else 0,
                1 if is_final else 0,
            ),
        )
        conn.commit()


def get_unsynced_events(
    limit: int = 20,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    now = _utc_now_iso()
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM pending_events
            WHERE status = 'PENDING_CREATE'
              AND (next_retry_at IS NULL OR next_retry_at <= ?)
            ORDER BY created_at ASC
            LIMIT ?
            """,
            (now, limit),
        ).fetchall()
        return [dict(row) for row in rows]


def get_unsynced_frames(
    limit: int = 30,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """Devuelve frames pendientes únicamente de eventos que ya tienen remote_event_id."""
    now = _utc_now_iso()
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT pf.*, pe.remote_event_id
            FROM pending_frames pf
            INNER JOIN pending_events pe ON pe.client_event_uuid = pf.client_event_uuid
            WHERE pf.status = 'PENDING'
              AND pe.remote_event_id IS NOT NULL
              AND (pf.next_retry_at IS NULL OR pf.next_retry_at <= ?)
            ORDER BY pf.id ASC
            LIMIT ?
            """,
            (now, limit),
        ).fetchall()
        return [dict(row) for row in rows]


def mark_event_synced(
    client_event_uuid: str,
    remote_event_id: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    with get_connection(db_path) as conn:
        conn.execute(
            """
            UPDATE pending_events
            SET remote_event_id = ?,
                status = 'SYNCED_EVENT',
                last_error = NULL,
                next_retry_at = NULL
            WHERE client_event_uuid = ?
            """,
            (remote_event_id, client_event_uuid),
        )
        conn.commit()


def mark_event_failed(
    client_event_uuid: str,
    error_message: str,
    max_retries: int = 50,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT retry_count FROM pending_events WHERE client_event_uuid = ?",
            (client_event_uuid,),
        ).fetchone()
        if not row:
            return
        retry_count = int(row["retry_count"]) + 1
        backoff_sec = min(300, 2 ** min(retry_count, 8))
        next_retry = (datetime.now(timezone.utc) + timedelta(seconds=backoff_sec)).isoformat()
        new_status = "FAILED_PERMANENT" if retry_count >= max_retries else "PENDING_CREATE"
        conn.execute(
            """
            UPDATE pending_events
            SET retry_count = ?,
                status = ?,
                next_retry_at = ?,
                last_error = ?
            WHERE client_event_uuid = ?
            """,
            (retry_count, new_status, next_retry, error_message[:500], client_event_uuid),
        )
        conn.commit()


def mark_frame_sent_and_cleanup(
    frame_id: int,
    remove_file: bool = True,
    db_path: Path | str = DEFAULT_DB_PATH,
    spool_dir: Optional[Path | str] = None,
) -> None:
    """Marca un frame como enviado, borra el JPEG local y cierra el evento padre si ya no faltan frames."""
    now = _utc_now_iso()
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT client_event_uuid, local_file_path FROM pending_frames WHERE id = ?",
            (frame_id,),
        ).fetchone()
        if not row:
            return

        client_event_uuid = row["client_event_uuid"]
        file_path = Path(row["local_file_path"])

        conn.execute(
            """
            UPDATE pending_frames
            SET status = 'SENT',
                sent_at = ?,
                last_error = NULL,
                next_retry_at = NULL
            WHERE id = ?
            """,
            (now, frame_id),
        )

        remaining = conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM pending_frames
            WHERE client_event_uuid = ? AND status NOT IN ('SENT', 'EXPIRED')
            """,
            (client_event_uuid,),
        ).fetchone()
        has_final = conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM pending_frames
            WHERE client_event_uuid = ? AND is_final = 1 AND status = 'SENT'
            """,
            (client_event_uuid,),
        ).fetchone()

        if remaining and int(remaining["cnt"]) == 0 and has_final and int(has_final["cnt"]) > 0:
            conn.execute(
                "UPDATE pending_events SET status = 'COMPLETED' WHERE client_event_uuid = ?",
                (client_event_uuid,),
            )

        conn.commit()

    if remove_file and file_path.exists() and not file_path.is_symlink():
        if spool_dir is not None:
            allowed_base = Path(spool_dir).resolve()
            resolved_file = file_path.resolve()
            if allowed_base not in resolved_file.parents:
                return
        try:
            file_path.unlink()
        except OSError:
            pass


def mark_frame_failed(
    frame_id: int,
    error_message: str,
    max_retries: int = 50,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT retry_count FROM pending_frames WHERE id = ?",
            (frame_id,),
        ).fetchone()
        if not row:
            return
        retry_count = int(row["retry_count"]) + 1
        backoff_sec = min(300, 2 ** min(retry_count, 8))
        next_retry = (datetime.now(timezone.utc) + timedelta(seconds=backoff_sec)).isoformat()
        new_status = "FAILED" if retry_count >= max_retries else "PENDING"
        conn.execute(
            """
            UPDATE pending_frames
            SET retry_count = ?,
                status = ?,
                next_retry_at = ?,
                last_error = ?
            WHERE id = ?
            """,
            (retry_count, new_status, next_retry, error_message[:500], frame_id),
        )
        conn.commit()


def mark_frame_evicted_by_path(
    local_file_path: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Marca como EXPIRED las filas cuyo JPEG fue purgado por cuota FIFO y cierra eventos vacíos."""
    if not Path(db_path).is_file():
        return
    with get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT id, client_event_uuid FROM pending_frames WHERE local_file_path = ? AND status = 'PENDING'",
            (local_file_path,),
        ).fetchall()
        if not rows:
            return
        frame_ids = [int(r["id"]) for r in rows]
        event_uuids = {str(r["client_event_uuid"]) for r in rows}
        for fid in frame_ids:
            conn.execute(
                """
                UPDATE pending_frames
                SET status = 'EXPIRED',
                    last_error = 'evicted_by_fifo_quota',
                    next_retry_at = NULL
                WHERE id = ?
                """,
                (fid,),
            )
        for ev_uuid in event_uuids:
            pending_cnt = conn.execute(
                "SELECT COUNT(*) AS cnt FROM pending_frames WHERE client_event_uuid = ? AND status = 'PENDING'",
                (ev_uuid,),
            ).fetchone()
            if pending_cnt and int(pending_cnt["cnt"]) == 0:
                conn.execute(
                    """
                    UPDATE pending_events
                    SET status = 'EXPIRED'
                    WHERE client_event_uuid = ? AND status IN ('PENDING_CREATE', 'SYNCED_EVENT')
                    """,
                    (ev_uuid,),
                )

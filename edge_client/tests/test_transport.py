from __future__ import annotations

import os
import time
from pathlib import Path

import numpy as np
import requests

from src.config.settings import load_settings
from src.storage.sqlite_db import get_connection, run_edge_migrations
from src.transport.burst_sender import BurstSender
from src.transport.offline_queue import OfflineQueueManager
from src.vision.yolo_worker import HumanDetectionResult


class FakeResponse:
    def __init__(self, status_code: int, json_data: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._json = json_data or {}
        self.text = text

    def json(self):
        return self._json


class FakeHttpSession:
    def __init__(self, fail_mode: bool = False):
        self.fail_mode = fail_mode
        self.posts: list[dict] = []

    def post(self, url, headers=None, json=None, data=None, files=None, timeout=None):
        self.posts.append(
            {
                "url": url,
                "headers": headers or {},
                "json": json,
                "data": data,
                "files": files,
            }
        )
        if self.fail_mode:
            raise requests.ConnectionError("central_server unreachable")

        if url.endswith("/api/v1/events"):
            return FakeResponse(201, {"event_id": "remote-evt-123"})
        if "/frames" in url:
            return FakeResponse(201, {"ok": True})
        if url.endswith("/api/v1/devices/heartbeat"):
            return FakeResponse(200, {"status": "ok"})
        return FakeResponse(404, {})


def _make_frame(val: int = 128) -> np.ndarray:
    return np.full((240, 320, 3), val, dtype=np.uint8)


def _make_detection(channel: int = 6) -> HumanDetectionResult:
    return HumanDetectionResult(
        channel=channel,
        human_confirmed=True,
        confidence=0.86,
        bbox=[120, 45, 310, 480],
        model_name="yolo11n",
        detected_at="2026-11-14T13:00:00Z",
        client_event_uuid="9c6a3d10-8e4b-4e92-a210-f9e0a1234567",
        frame=_make_frame(),
    )


def test_burst_sender_streams_15_frames_online(tmp_path: Path):
    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    suggestions_dir = tmp_path / "suggestions"
    run_edge_migrations(db_path)

    settings = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "rpi5-cliente-001",
            "EDGE_API_KEY": "super-secret-key",
            "BURST_DURATION_SECONDS": "15",
            "BURST_FPS": "1",
            "EDGE_SUGGESTIONS_DIR": str(suggestions_dir),
        }
    )
    session = FakeHttpSession(fail_mode=False)
    queue_mgr = OfflineQueueManager(
        settings=settings,
        db_path=db_path,
        spool_dir=spool_dir,
        suggestions_dir=suggestions_dir,
        http_session=session,
    )
    sender = BurstSender(
        settings=settings,
        queue_manager=queue_mgr,
        http_session=session,
        sleep_fn=lambda _: None,
    )

    summary = sender.send_burst(
        detection=_make_detection(channel=6),
        hd_frame_provider=lambda: _make_frame(200),
        person_presence_fn=lambda frame: (True, 0.85, [100, 40, 280, 460]),
    )

    assert summary["frames_sent"] == 15
    assert summary["early_exit"] is False

    event_posts = [p for p in session.posts if p["url"].endswith("/api/v1/events")]
    frame_posts = [p for p in session.posts if "/frames" in p["url"]]
    assert len(event_posts) == 1
    assert event_posts[0]["headers"]["X-Device-Id"] == "rpi5-cliente-001"
    assert event_posts[0]["headers"]["X-Api-Key"] == "super-secret-key"
    assert event_posts[0]["json"]["camera_channel"] == 6
    assert event_posts[0]["json"]["client_event_uuid"] == "9c6a3d10-8e4b-4e92-a210-f9e0a1234567"

    assert len(frame_posts) == 15
    assert frame_posts[0]["data"]["sequence_number"] == "1"
    assert frame_posts[0]["data"]["is_final"] == "false"
    assert frame_posts[-1]["data"]["sequence_number"] == "15"
    assert frame_posts[-1]["data"]["is_final"] == "true"
    assert frame_posts[-1]["data"]["person_present"] == "true"

    # Al completar el envío online, el spool queda limpio y el evento COMPLETED en SQLite
    assert list(spool_dir.glob("*.jpg")) == []
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT status, remote_event_id FROM pending_events").fetchone()
        assert row["status"] == "COMPLETED"
        assert row["remote_event_id"] == "remote-evt-123"


def test_burst_sender_stops_early_when_person_leaves_frame(tmp_path: Path):
    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    run_edge_migrations(db_path)

    settings = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "rpi5-cliente-001",
            "EDGE_API_KEY": "key",
            "BURST_DURATION_SECONDS": "15",
            "BURST_FPS": "1",
            "SAVE_LOCAL_SUGGESTIONS": "false",
        }
    )
    session = FakeHttpSession(fail_mode=False)
    queue_mgr = OfflineQueueManager(
        settings=settings,
        db_path=db_path,
        spool_dir=spool_dir,
        http_session=session,
    )
    sender = BurstSender(
        settings=settings,
        queue_manager=queue_mgr,
        http_session=session,
        sleep_fn=lambda _: None,
    )

    call_idx = [0]

    def presence_fn(frame):
        call_idx[0] += 1
        if call_idx[0] <= 3:
            return True, 0.80, [10, 10, 80, 180]
        return False, 0.0, None

    summary = sender.send_burst(
        detection=_make_detection(channel=1),
        hd_frame_provider=lambda: _make_frame(),
        person_presence_fn=presence_fn,
    )

    assert summary["frames_sent"] == 4
    assert summary["early_exit"] is True

    frame_posts = [p for p in session.posts if "/frames" in p["url"]]
    assert len(frame_posts) == 4
    assert frame_posts[-1]["data"]["sequence_number"] == "4"
    assert frame_posts[-1]["data"]["person_present"] == "false"
    assert frame_posts[-1]["data"]["is_final"] == "true"


def test_offline_queue_persists_during_outage_and_syncs_on_reconnect(tmp_path: Path):
    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    run_edge_migrations(db_path)

    settings = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "rpi5-cliente-001",
            "EDGE_API_KEY": "key",
            "BURST_DURATION_SECONDS": "3",
            "BURST_FPS": "1",
            "SAVE_LOCAL_SUGGESTIONS": "false",
        }
    )
    session = FakeHttpSession(fail_mode=True)
    queue_mgr = OfflineQueueManager(
        settings=settings,
        db_path=db_path,
        spool_dir=spool_dir,
        http_session=session,
    )
    sender = BurstSender(
        settings=settings,
        queue_manager=queue_mgr,
        http_session=session,
        sleep_fn=lambda _: None,
    )

    summary = sender.send_burst(
        detection=_make_detection(channel=2),
        hd_frame_provider=lambda: _make_frame(),
        person_presence_fn=lambda frame: (True, 0.90, [10, 10, 100, 200]),
    )

    assert summary["queued_offline"] is True
    assert len(list(spool_dir.glob("*.jpg"))) == 3

    with get_connection(db_path) as conn:
        ev = conn.execute("SELECT status, next_retry_at FROM pending_events").fetchone()
        assert ev["status"] == "PENDING_CREATE"
        # Limpiar next_retry_at para simular que ya pasó la ventana de backoff
        conn.execute("UPDATE pending_events SET next_retry_at = NULL")
        conn.execute("UPDATE pending_frames SET next_retry_at = NULL")
        conn.commit()

    # Recuperar red y sincronizar
    session.fail_mode = False
    sync_stats = queue_mgr.sync_pending()
    assert sync_stats["events_synced"] == 1
    assert sync_stats["frames_synced"] == 3
    assert list(spool_dir.glob("*.jpg")) == []

    with get_connection(db_path) as conn:
        ev_after = conn.execute("SELECT status, remote_event_id FROM pending_events").fetchone()
        assert ev_after["status"] == "COMPLETED"
        assert ev_after["remote_event_id"] == "remote-evt-123"


def test_offline_queue_enforces_fifo_disk_quota(tmp_path: Path):
    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir(parents=True, exist_ok=True)
    run_edge_migrations(db_path)

    settings = load_settings({"MAX_SPOOL_SIZE_MB": "0.001"})
    queue_mgr = OfflineQueueManager(settings=settings, db_path=db_path, spool_dir=spool_dir)

    f1 = spool_dir / "old_1.jpg"
    f2 = spool_dir / "mid_2.jpg"
    f3 = spool_dir / "new_3.jpg"
    for idx, f in enumerate((f1, f2, f3)):
        f.write_bytes(b"X" * 500)
        ts = time.time() - (30 - idx * 10)
        os.utime(f, (ts, ts))

    removed = queue_mgr.enforce_spool_quota(max_bytes=1000)
    assert removed >= 1
    assert not f1.exists()
    assert f3.exists()


def test_heartbeat_sends_device_telemetry(tmp_path: Path):
    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    run_edge_migrations(db_path)

    settings = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "rpi5-cliente-001",
            "EDGE_API_KEY": "key-hb",
        }
    )
    session = FakeHttpSession(fail_mode=False)
    queue_mgr = OfflineQueueManager(
        settings=settings,
        db_path=db_path,
        spool_dir=spool_dir,
        http_session=session,
    )
    sender = BurstSender(settings=settings, queue_manager=queue_mgr, http_session=session)

    ok = sender.send_heartbeat(
        cameras_online=[1, 4],
        cameras_offline=[6],
        telemetry_fn=lambda: {"cpu_temp_c": 54.2, "cpu_percent": 31.0, "ram_percent": 42.5},
    )
    assert ok is True
    hb_posts = [p for p in session.posts if p["url"].endswith("/api/v1/devices/heartbeat")]
    assert len(hb_posts) == 1
    assert hb_posts[0]["headers"]["X-Device-Id"] == "rpi5-cliente-001"
    assert hb_posts[0]["headers"]["X-Api-Key"] == "key-hb"
    assert hb_posts[0]["json"]["cameras_online"] == [1, 4]
    assert hb_posts[0]["json"]["cameras_offline"] == [6]
    assert hb_posts[0]["json"]["cpu_temp_c"] == 54.2


def test_sync_pending_skips_in_flight_events_and_closes_sqlite_connections(tmp_path: Path):
    import sqlite3
    import pytest

    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    run_edge_migrations(db_path)

    # Verificar cierre determinístico de SQLite al salir del bloque with
    with get_connection(db_path) as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")

    settings = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "rpi5-cliente-001",
            "EDGE_API_KEY": "key",
            "SAVE_LOCAL_SUGGESTIONS": "false",
        }
    )
    session = FakeHttpSession(fail_mode=False)
    queue_mgr = OfflineQueueManager(
        settings=settings,
        db_path=db_path,
        spool_dir=spool_dir,
        http_session=session,
    )
    detection = _make_detection(channel=1)
    safe_uuid = queue_mgr.enqueue_detection(detection)
    queue_mgr.save_and_enqueue_frame(
        client_event_uuid=safe_uuid,
        sequence_number=1,
        frame=_make_frame(),
        person_present=True,
        is_final=True,
    )

    # Mientras el evento está en vuelo, sync_pending() debe ignorarlo
    queue_mgr.mark_in_flight(safe_uuid)
    stats_during = queue_mgr.sync_pending()
    assert stats_during["events_synced"] == 0
    assert stats_during["frames_synced"] == 0
    assert session.posts == []

    # Al liberar el estado in-flight, sync_pending() sincroniza todo normalmente
    queue_mgr.unmark_in_flight(safe_uuid)
    stats_after = queue_mgr.sync_pending()
    assert stats_after["events_synced"] == 1
    assert stats_after["frames_synced"] == 1

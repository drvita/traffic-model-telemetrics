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
            "BURST_MAX_DURATION_SECONDS": "15",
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
    assert frame_posts[0]["data"]["is_first"] == "true"
    assert frame_posts[0]["data"]["is_final"] == "false"
    assert frame_posts[-1]["data"]["sequence_number"] == "15"
    assert frame_posts[-1]["data"]["is_first"] == "false"
    assert frame_posts[-1]["data"]["is_final"] == "true"
    assert frame_posts[-1]["data"]["person_present"] == "true"

    # Al completar el envío online, el spool queda limpio y el evento COMPLETED en SQLite
    assert list(spool_dir.glob("*.jpg")) == []
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT status, remote_event_id FROM pending_events").fetchone()
        assert row["status"] == "COMPLETED"
        assert row["remote_event_id"] == "remote-evt-123"


def test_burst_sender_completes_15_frames_if_person_leaves_at_frame_7(tmp_path: Path):
    """Situación 1: si YOLO pierde al humano en el frame 7, completa los 15 frames mínimos antes de cerrar."""
    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    run_edge_migrations(db_path)

    settings = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "rpi5-cliente-001",
            "EDGE_API_KEY": "key",
            "BURST_DURATION_SECONDS": "15",
            "BURST_MAX_DURATION_SECONDS": "60",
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
        # Frames 1..6 con humano; a partir del frame 7 ya no hay humano
        if call_idx[0] <= 6:
            return True, 0.84, [10, 10, 80, 180]
        return False, 0.0, None

    summary = sender.send_burst(
        detection=_make_detection(channel=4),
        hd_frame_provider=lambda: _make_frame(),
        person_presence_fn=presence_fn,
    )

    assert summary["frames_sent"] == 15
    assert summary["early_exit"] is True
    assert summary["extended_series"] is False
    assert summary["capped_by_max_frames"] is False

    frame_posts = [p for p in session.posts if "/frames" in p["url"]]
    assert len(frame_posts) == 15
    assert frame_posts[0]["data"]["sequence_number"] == "1"
    assert frame_posts[0]["data"]["is_first"] == "true"
    assert frame_posts[0]["data"]["is_final"] == "false"
    # En frame 7 aunque person_present=false, NO cierra prematuramente
    assert frame_posts[6]["data"]["sequence_number"] == "7"
    assert frame_posts[6]["data"]["person_present"] == "false"
    assert frame_posts[6]["data"]["is_final"] == "false"
    assert frame_posts[-1]["data"]["sequence_number"] == "15"
    assert frame_posts[-1]["data"]["person_present"] == "false"
    assert frame_posts[-1]["data"]["is_final"] == "true"


def test_burst_sender_reappears_before_15_and_extends_to_30_frames(tmp_path: Path):
    """Situación 1b y 2: si el humano vuelve o sigue presente >15s, continúa hasta 3 frames consecutivos sin humano."""
    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    run_edge_migrations(db_path)

    settings = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "rpi5-cliente-001",
            "EDGE_API_KEY": "key",
            "BURST_DURATION_SECONDS": "15",
            "BURST_MAX_DURATION_SECONDS": "60",
            "BURST_EMPTY_STREAK_TO_CLOSE": "3",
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
        seq = call_idx[0]
        # Oclusión temporal en 7..10, reaparece en 11..27, sale definitivamente en 28, 29, 30
        if 7 <= seq <= 10 or seq >= 28:
            return False, 0.0, None
        return True, 0.88, [20, 20, 120, 240]

    summary = sender.send_burst(
        detection=_make_detection(channel=4),
        hd_frame_provider=lambda: _make_frame(),
        person_presence_fn=presence_fn,
    )

    assert summary["frames_sent"] == 30
    assert summary["early_exit"] is False
    assert summary["extended_series"] is True
    assert summary["capped_by_max_frames"] is False
    assert summary["consecutive_no_human"] == 3

    frame_posts = [p for p in session.posts if "/frames" in p["url"]]
    assert len(frame_posts) == 30
    assert frame_posts[0]["data"]["is_first"] == "true"
    assert frame_posts[14]["data"]["sequence_number"] == "15"
    assert frame_posts[14]["data"]["is_final"] == "false"
    # En 28 y 29 (1.º y 2.º sin humano) NO cierra todavía
    assert frame_posts[27]["data"]["is_final"] == "false"
    assert frame_posts[28]["data"]["is_final"] == "false"
    # En 30 (3.º consecutivo sin humano) cierra la serie
    assert frame_posts[29]["data"]["sequence_number"] == "30"
    assert frame_posts[29]["data"]["person_present"] == "false"
    assert frame_posts[29]["data"]["is_final"] == "true"


def test_burst_sender_caps_continuous_street_traffic_at_max_duration(tmp_path: Path):
    """Mitigación de calle con mucho tránsito: corta al alcanzar BURST_MAX_DURATION_SECONDS."""
    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    run_edge_migrations(db_path)

    settings = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "rpi5-cliente-001",
            "EDGE_API_KEY": "key",
            "BURST_DURATION_SECONDS": "15",
            "BURST_MAX_DURATION_SECONDS": "20",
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

    summary = sender.send_burst(
        detection=_make_detection(channel=4),
        hd_frame_provider=lambda: _make_frame(),
        person_presence_fn=lambda frame: (True, 0.90, [10, 10, 90, 200]),
    )

    assert summary["frames_sent"] == 20
    assert summary["extended_series"] is True
    assert summary["capped_by_max_frames"] is True
    frame_posts = [p for p in session.posts if "/frames" in p["url"]]
    assert len(frame_posts) == 20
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


def test_enforce_spool_quota_handles_concurrent_unlink_without_crashing(
    tmp_path: Path, monkeypatch
):
    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir(parents=True, exist_ok=True)
    run_edge_migrations(db_path)

    settings = load_settings({"MAX_SPOOL_SIZE_MB": "0.001"})
    queue_mgr = OfflineQueueManager(settings=settings, db_path=db_path, spool_dir=spool_dir)

    vanishing = spool_dir / "vanished_1.jpg"
    keeper = spool_dir / "keeper_2.jpg"
    vanishing.write_bytes(b"A" * 800)
    keeper.write_bytes(b"B" * 800)

    orig_stat = Path.stat

    def fake_stat(self: Path, *args, **kwargs):
        if self.name == "vanished_1.jpg":
            self.unlink(missing_ok=True)
            raise FileNotFoundError(self)
        return orig_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", fake_stat)
    removed = queue_mgr.enforce_spool_quota(max_bytes=500)
    assert removed >= 1


def test_burst_sender_circuit_breaks_to_offline_spool_on_midburst_http_error(tmp_path: Path):
    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    run_edge_migrations(db_path)

    settings = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "rpi5-cliente-001",
            "EDGE_API_KEY": "key-midburst",
            "BURST_DURATION_SECONDS": "5",
            "BURST_MAX_DURATION_SECONDS": "5",
            "BURST_FPS": "1",
            "SAVE_LOCAL_SUGGESTIONS": "false",
        }
    )

    class MidBurstDropSession(FakeHttpSession):
        def __init__(self) -> None:
            super().__init__(fail_mode=False)
            self.frame_attempts = 0

        def post(self, url: str, json=None, data=None, files=None, headers=None, timeout=None):
            if "/frames" in url:
                self.frame_attempts += 1
                if self.frame_attempts == 2:
                    raise requests.Timeout("Drop en frame 2")
            return super().post(url, json=json, data=data, files=files, headers=headers, timeout=timeout)

    session = MidBurstDropSession()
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
        detection=_make_detection(channel=4),
        hd_frame_provider=lambda: _make_frame(),
        person_presence_fn=lambda frame: (True, 0.90, [10, 10, 100, 200]),
    )

    assert summary["frames_sent"] == 1
    assert summary["frames_queued"] == 4
    assert summary["queued_offline"] is True
    # Solo intentó crear evento + frame 1 + frame 2 fallido; frames 3..5 pasaron directos a spool
    assert session.frame_attempts == 2


def test_preroll_buffer_samples_at_1fps_and_evicts_oldest():
    from src.capture.preroll_buffer import PreRollBuffer

    clock = [100.0]
    ts_idx = [0]

    def utc_gen() -> str:
        ts_idx[0] += 1
        return f"2026-11-14T20:00:0{ts_idx[0]}+00:00"

    buf = PreRollBuffer(
        seconds=3,
        fps=1,
        time_fn=lambda: clock[0],
        utc_now_fn=utc_gen,
    )

    # Múltiples pushes sub-segundo (< 1.0s) solo deben aceptar el primero del segundo 100
    assert buf.push(_make_frame(10)) is True
    clock[0] += 0.2
    assert buf.push(_make_frame(11)) is False
    clock[0] += 0.3
    assert buf.push(_make_frame(12)) is False

    # Empujar en t=101, 102, 103 y 104 -> buffer de capacidad 3 conserva los 3 más recientes
    for val in (20, 30, 40, 50):
        clock[0] += 1.0
        assert buf.push(_make_frame(val)) is True

    snap = buf.snapshot_recent()
    assert len(snap) == 3
    assert [int(item.frame.mean()) for item in snap] == [30, 40, 50]
    assert snap[0].captured_at == "2026-11-14T20:00:03+00:00"
    assert snap[2].captured_at == "2026-11-14T20:00:05+00:00"

    # Mutar el array original fuera no debe alterar la copia almacenada
    ext_frame = _make_frame(77)
    clock[0] += 1.0
    assert buf.push(ext_frame) is True
    ext_frame[:] = 0
    snap_after = buf.snapshot_recent()
    assert int(snap_after[-1].frame.mean()) == 77

    # Frames más viejos que max_age_seconds se descartan
    clock[0] += 15.0
    assert buf.snapshot_recent(max_age_seconds=5.0) == []

    # clear() vacía buffer y permite muestrear de nuevo de inmediato
    buf.clear()
    assert len(buf) == 0
    assert buf.push(_make_frame(88)) is True
    assert len(buf) == 1


def test_burst_sender_prepends_3_preroll_frames_and_detection_frame_for_fast_passerby(
    tmp_path: Path,
):
    from src.capture.preroll_buffer import PreRollFrame

    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    run_edge_migrations(db_path)

    settings = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "rpi5-cliente-001",
            "EDGE_API_KEY": "key-preroll",
            "BURST_DURATION_SECONDS": "15",
            "BURST_MAX_DURATION_SECONDS": "60",
            "BURST_PRE_ROLL_SECONDS": "3",
            "BURST_EMPTY_STREAK_TO_CLOSE": "3",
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

    pre_roll = [
        PreRollFrame(frame=_make_frame(10), captured_at="2026-11-14T19:59:57+00:00", mono_ts=97.0),
        PreRollFrame(frame=_make_frame(20), captured_at="2026-11-14T19:59:58+00:00", mono_ts=98.0),
        PreRollFrame(frame=_make_frame(30), captured_at="2026-11-14T19:59:59+00:00", mono_ts=99.0),
    ]
    detection = HumanDetectionResult(
        channel=4,
        human_confirmed=True,
        confidence=0.91,
        bbox=[100, 40, 260, 420],
        model_name="yolo11n",
        detected_at="2026-11-14T20:00:00+00:00",
        client_event_uuid="7a7a7a7a-1111-4111-8111-111111111111",
        frame=_make_frame(40),
        pre_roll_frames=pre_roll,
    )

    evaluated_means: list[int] = []
    live_calls = [0]

    def hd_provider():
        live_calls[0] += 1
        return _make_frame(120)

    def presence_fn(frame: np.ndarray):
        mean_val = int(round(float(frame.mean())))
        evaluated_means.append(mean_val)
        # Humano cruzó rápido solo en T-1s (val=30) y T0 (val=40); en vivo (val=120) ya salió
        if 25 <= mean_val <= 45:
            return True, 0.89, [40, 20, 140, 210]
        return False, 0.0, None

    summary = sender.send_burst(
        detection=detection,
        hd_frame_provider=hd_provider,
        person_presence_fn=presence_fn,
    )

    assert summary["frames_sent"] == 15
    assert summary["early_exit"] is True
    assert summary["extended_series"] is False
    # 3 pre-roll + 1 frame T0 = 4 frames desde RAM; los otros 11 vinieron del stream HD en vivo
    assert live_calls[0] == 11
    assert evaluated_means[:4] == [10, 20, 30, 40]

    frame_posts = [p for p in session.posts if "/frames" in p["url"]]
    assert len(frame_posts) == 15
    assert frame_posts[0]["data"]["captured_at"] == "2026-11-14T19:59:57+00:00"
    assert frame_posts[0]["data"]["person_present"] == "false"
    assert frame_posts[0]["data"]["is_first"] == "true"
    assert frame_posts[1]["data"]["captured_at"] == "2026-11-14T19:59:58+00:00"
    assert frame_posts[2]["data"]["captured_at"] == "2026-11-14T19:59:59+00:00"
    assert frame_posts[2]["data"]["person_present"] == "true"
    assert frame_posts[3]["data"]["captured_at"] == "2026-11-14T20:00:00+00:00"
    assert frame_posts[3]["data"]["person_present"] == "true"
    assert frame_posts[14]["data"]["sequence_number"] == "15"
    assert frame_posts[14]["data"]["person_present"] == "false"
    assert frame_posts[14]["data"]["is_final"] == "true"


def test_burst_sender_with_preroll_extends_past_15_until_3_empty_frames(tmp_path: Path):
    from src.capture.preroll_buffer import PreRollFrame

    db_path = tmp_path / "edge_buffer.db"
    spool_dir = tmp_path / "spool"
    run_edge_migrations(db_path)

    settings = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "rpi5-cliente-001",
            "EDGE_API_KEY": "key-preroll-ext",
            "BURST_DURATION_SECONDS": "15",
            "BURST_MAX_DURATION_SECONDS": "60",
            "BURST_PRE_ROLL_SECONDS": "3",
            "BURST_EMPTY_STREAK_TO_CLOSE": "3",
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

    pre_roll = [
        PreRollFrame(frame=_make_frame(10), captured_at="2026-11-14T19:59:57+00:00", mono_ts=97.0),
        PreRollFrame(frame=_make_frame(20), captured_at="2026-11-14T19:59:58+00:00", mono_ts=98.0),
        PreRollFrame(frame=_make_frame(30), captured_at="2026-11-14T19:59:59+00:00", mono_ts=99.0),
    ]
    detection = HumanDetectionResult(
        channel=1,
        human_confirmed=True,
        confidence=0.92,
        bbox=[10, 10, 90, 210],
        model_name="yolo11n",
        detected_at="2026-11-14T20:00:00+00:00",
        client_event_uuid="8b8b8b8b-2222-4222-8222-222222222222",
        frame=_make_frame(40),
        pre_roll_frames=pre_roll,
    )

    live_idx = [0]

    def hd_provider():
        live_idx[0] += 1
        # seq=5..15 (11 frames en vivo) aún con humano; seq=16,17,18 ya sin humano
        return _make_frame(45 if live_idx[0] <= 11 else 150)

    def presence_fn(frame: np.ndarray):
        mean_val = int(round(float(frame.mean())))
        if mean_val <= 60:
            return True, 0.87, [10, 10, 80, 180]
        return False, 0.0, None

    summary = sender.send_burst(
        detection=detection,
        hd_frame_provider=hd_provider,
        person_presence_fn=presence_fn,
    )

    assert summary["frames_sent"] == 18
    assert summary["early_exit"] is False
    assert summary["extended_series"] is True
    assert summary["consecutive_no_human"] == 3

    frame_posts = [p for p in session.posts if "/frames" in p["url"]]
    assert len(frame_posts) == 18
    assert frame_posts[14]["data"]["sequence_number"] == "15"
    assert frame_posts[14]["data"]["person_present"] == "true"
    assert frame_posts[14]["data"]["is_final"] == "false"
    assert frame_posts[17]["data"]["sequence_number"] == "18"
    assert frame_posts[17]["data"]["is_final"] == "true"


def test_burst_sender_zero_preroll_disables_rewind_and_real_sleep_skips_ram_frames(
    tmp_path: Path, monkeypatch
):
    from src.capture.preroll_buffer import PreRollBuffer, PreRollFrame

    # 1. PreRollBuffer(seconds=0) no almacena nada y retorna lista vacía
    buf_zero = PreRollBuffer(seconds=0, fps=1)
    assert buf_zero.push(_make_frame(50)) is False
    assert buf_zero.snapshot_recent() == []

    # 2. BURST_PRE_ROLL_SECONDS=0 omite rewind_queue aunque se entreguen frames pre-roll
    db_path = tmp_path / "edge_zero.db"
    spool_dir = tmp_path / "spool_zero"
    run_edge_migrations(db_path)

    settings_zero = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "rpi5-cliente-001",
            "EDGE_API_KEY": "key-zero",
            "BURST_DURATION_SECONDS": "4",
            "BURST_MAX_DURATION_SECONDS": "4",
            "BURST_PRE_ROLL_SECONDS": "0",
            "BURST_FPS": "1",
            "SAVE_LOCAL_SUGGESTIONS": "false",
        }
    )
    assert settings_zero.burst_pre_roll_seconds == 0
    session_zero = FakeHttpSession(fail_mode=False)
    queue_zero = OfflineQueueManager(
        settings=settings_zero,
        db_path=db_path,
        spool_dir=spool_dir,
        http_session=session_zero,
    )
    sender_zero = BurstSender(
        settings=settings_zero,
        queue_manager=queue_zero,
        http_session=session_zero,
        sleep_fn=lambda _: None,
    )
    live_calls_zero = [0]

    def live_zero():
        live_calls_zero[0] += 1
        return _make_frame(140)

    sender_zero.send_burst(
        detection=_make_detection(channel=1),
        hd_frame_provider=live_zero,
        person_presence_fn=lambda _: (True, 0.9, [10, 10, 80, 180]),
        pre_roll_frames=[
            PreRollFrame(frame=_make_frame(10), captured_at="2026-11-14T19:59:59+00:00", mono_ts=99.0)
        ],
    )
    assert live_calls_zero[0] == 4

    # 3. Cuando _sleep_fn es time.sleep, los frames pre-roll + T0 en RAM se drenan sin dormir
    db_fast = tmp_path / "edge_fast.db"
    spool_fast = tmp_path / "spool_fast"
    run_edge_migrations(db_fast)
    settings_fast = load_settings(
        {
            "CENTRAL_API_URL": "http://localhost:8000",
            "EDGE_DEVICE_ID": "rpi5-cliente-001",
            "EDGE_API_KEY": "key-fast",
            "BURST_DURATION_SECONDS": "6",
            "BURST_MAX_DURATION_SECONDS": "6",
            "BURST_PRE_ROLL_SECONDS": "3",
            "BURST_FPS": "1",
            "SAVE_LOCAL_SUGGESTIONS": "false",
        }
    )
    sleep_calls: list[float] = []
    monkeypatch.setattr(time, "sleep", lambda sec: sleep_calls.append(sec))

    session_fast = FakeHttpSession(fail_mode=False)
    queue_fast = OfflineQueueManager(
        settings=settings_fast,
        db_path=db_fast,
        spool_dir=spool_fast,
        http_session=session_fast,
    )
    sender_fast = BurstSender(
        settings=settings_fast,
        queue_manager=queue_fast,
        http_session=session_fast,
    )
    sender_fast.send_burst(
        detection=_make_detection(channel=4),
        hd_frame_provider=lambda: _make_frame(130),
        person_presence_fn=lambda _: (True, 0.9, [10, 10, 80, 180]),
        pre_roll_frames=[
            PreRollFrame(frame=_make_frame(10), captured_at="2026-11-14T19:59:57+00:00", mono_ts=97.0),
            PreRollFrame(frame=_make_frame(20), captured_at="2026-11-14T19:59:58+00:00", mono_ts=98.0),
            PreRollFrame(frame=_make_frame(30), captured_at="2026-11-14T19:59:59+00:00", mono_ts=99.0),
        ],
    )
    # seq 1..4 en RAM -> 0 sleeps; seq 5 (live) -> 1 sleep antes de seq 6 (final)
    assert len(sleep_calls) == 1


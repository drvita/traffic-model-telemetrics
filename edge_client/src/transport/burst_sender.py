from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np
import requests

from src.config.settings import EdgeSettings, build_device_auth_headers, load_settings
from src.diagnostics import safe_diag_call
from src.storage.sqlite_db import (
    mark_event_failed,
    mark_event_synced,
    mark_frame_failed,
    mark_frame_sent_and_cleanup,
)
from src.transport.offline_queue import OfflineQueueManager
from src.vision.yolo_worker import HumanDetectionResult

logger = logging.getLogger("edge_client.transport.burst_sender")


def collect_device_telemetry() -> dict[str, float]:
    """Lee métricas livianas del nodo Edge (temperatura RPi5, CPU %, RAM %)."""
    cpu_temp_c = 0.0
    thermal_file = Path("/sys/class/thermal/thermal_zone0/temp")
    if thermal_file.is_file():
        try:
            cpu_temp_c = round(float(thermal_file.read_text(encoding="utf-8").strip()) / 1000.0, 1)
        except (OSError, ValueError):
            cpu_temp_c = 0.0

    cpu_percent = 0.0
    ram_percent = 0.0
    try:
        import psutil

        cpu_percent = float(psutil.cpu_percent(interval=None))
        ram_percent = float(psutil.virtual_memory().percent)
    except Exception:
        try:
            load1, _, _ = os.getloadavg()
            cores = os.cpu_count() or 1
            cpu_percent = round(min(100.0, (load1 / cores) * 100.0), 1)
        except OSError:
            cpu_percent = 0.0

    return {
        "cpu_temp_c": cpu_temp_c,
        "cpu_percent": cpu_percent,
        "ram_percent": ram_percent,
    }


class BurstSender:
    """Envía ráfagas HD (1 FPS x 15s) y heartbeats hacia central_server con respaldo offline."""

    def __init__(
        self,
        settings: Optional[EdgeSettings] = None,
        queue_manager: Optional[OfflineQueueManager] = None,
        http_session: Optional[requests.Session] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
    ) -> None:
        self.settings = settings or load_settings()
        self.http_session = http_session or requests.Session()
        self.queue_manager = queue_manager or OfflineQueueManager(
            settings=self.settings,
            http_session=self.http_session,
        )
        self._sleep_fn = sleep_fn or time.sleep

    def send_burst(
        self,
        detection: HumanDetectionResult,
        hd_frame_provider: Callable[[], Optional[np.ndarray]],
        person_presence_fn: Callable[[np.ndarray], tuple[bool, float, Optional[list[int]]]],
    ) -> dict[str, Any]:
        """Registra evento humano y transmite hasta 15 frames HD (1 FPS) con cierre temprano."""
        safe_uuid = self.queue_manager.enqueue_detection(detection)
        self.queue_manager.mark_in_flight(safe_uuid)
        try:
            event_payload = {
                "client_event_uuid": safe_uuid,
                "device_id": self.settings.edge_device_id,
                "camera_channel": int(detection.channel),
                "detected_at": detection.detected_at,
                "confidence": round(float(detection.confidence), 4),
                "bbox": list(detection.bbox),
                "model": detection.model_name,
            }

            remote_event_id: Optional[str] = None
            queued_offline = False
            try:
                remote_event_id = self.queue_manager.post_event(event_payload)
                mark_event_synced(safe_uuid, remote_event_id, db_path=self.queue_manager.db_path)
            except Exception as exc:
                queued_offline = True
                mark_event_failed(safe_uuid, str(exc), db_path=self.queue_manager.db_path)
                logger.warning("central_server sin respuesta al crear evento %s: %s", safe_uuid, exc)

            total_frames = max(
                1, int(self.settings.burst_duration_seconds) * max(1, int(self.settings.burst_fps))
            )
            interval = 1.0 / max(1, int(self.settings.burst_fps))
            frames_sent = 0
            frames_queued = 0
            early_exit = False

            for seq in range(1, total_frames + 1):
                frame = hd_frame_provider()
                if frame is None:
                    frame = detection.frame
                if frame is None:
                    logger.warning(
                        "Sin frame HD disponible en secuencia %d/%d para evento %s",
                        seq,
                        total_frames,
                        safe_uuid,
                    )
                    break

                person_present, frame_conf, frame_bbox = person_presence_fn(frame)
                is_final = (seq >= total_frames) or (not person_present)
                captured_at = datetime.now(timezone.utc).isoformat()

                frame_id, spool_path = self.queue_manager.save_and_enqueue_frame(
                    client_event_uuid=safe_uuid,
                    sequence_number=seq,
                    frame=frame,
                    captured_at=captured_at,
                    person_present=person_present,
                    is_final=is_final,
                    bbox=frame_bbox,
                    confidence=frame_conf,
                )

                if remote_event_id is not None:
                    try:
                        self.queue_manager.post_frame(
                            remote_event_id=remote_event_id,
                            sequence_number=seq,
                            file_path=spool_path,
                            captured_at=captured_at,
                            person_present=person_present,
                            is_final=is_final,
                        )
                        mark_frame_sent_and_cleanup(
                            frame_id,
                            remove_file=True,
                            db_path=self.queue_manager.db_path,
                            spool_dir=self.queue_manager.spool_dir,
                        )
                        frames_sent += 1
                    except Exception as exc:
                        queued_offline = True
                        frames_queued += 1
                        mark_frame_failed(frame_id, str(exc), db_path=self.queue_manager.db_path)
                        logger.warning("Fallo envío frame %d (%s); encolado offline.", seq, exc)
                else:
                    frames_queued += 1

                if is_final:
                    early_exit = not person_present
                    break

                self._sleep_fn(interval)

            safe_diag_call(
                getattr(self.queue_manager, "diag_state", None),
                "record_burst_completed",
                channel=int(detection.channel),
                client_event_uuid=safe_uuid,
                frames_sent=frames_sent,
                frames_queued=frames_queued,
                early_exit=early_exit,
            )
            return {
                "client_event_uuid": safe_uuid,
                "remote_event_id": remote_event_id,
                "frames_sent": frames_sent,
                "frames_queued": frames_queued,
                "early_exit": early_exit,
                "queued_offline": queued_offline,
            }
        finally:
            self.queue_manager.unmark_in_flight(safe_uuid)

    def send_heartbeat(
        self,
        cameras_online: list[int],
        cameras_offline: list[int],
        telemetry_fn: Optional[Callable[[], dict[str, float]]] = None,
        timeout: float = 5.0,
    ) -> bool:
        """Envía telemetría de salud del nodo Edge cada 60s hacia central_server."""
        metrics = (telemetry_fn or collect_device_telemetry)()
        payload = {
            "device_id": self.settings.edge_device_id,
            "cpu_temp_c": float(metrics.get("cpu_temp_c", 0.0)),
            "cpu_percent": float(metrics.get("cpu_percent", 0.0)),
            "ram_percent": float(metrics.get("ram_percent", 0.0)),
            "cameras_online": [int(c) for c in cameras_online],
            "cameras_offline": [int(c) for c in cameras_offline],
        }
        url = f"{self.settings.central_api_url}/api/v1/devices/heartbeat"
        headers = build_device_auth_headers(self.settings.edge_device_id, self.settings.edge_api_key)
        try:
            with self.queue_manager._http_lock:
                resp = self.http_session.post(url, headers=headers, json=payload, timeout=timeout)
            ok = resp.status_code in (200, 201, 204)
            safe_diag_call(
                getattr(self.queue_manager, "diag_state", None),
                "record_central_result",
                url=self.settings.central_api_url,
                reachable=ok,
                status_code=resp.status_code,
                error=None if ok else f"HTTP {resp.status_code}",
            )
            return ok
        except requests.RequestException as exc:
            logger.debug("Heartbeat sin respuesta de central_server: %s", exc)
            safe_diag_call(
                getattr(self.queue_manager, "diag_state", None),
                "record_central_result",
                url=self.settings.central_api_url,
                reachable=False,
                status_code=None,
                error=str(exc),
            )
            return False

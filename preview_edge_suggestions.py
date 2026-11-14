#!/usr/bin/env python3
"""Visualizador local OpenCV para inspeccionar lo que edge_client sugiere revisar.

Uso recomendado desde la raíz del repositorio:
    ./venv/bin/python preview_edge_suggestions.py
    ./venv/bin/python preview_edge_suggestions.py --live
    ./venv/bin/python preview_edge_suggestions.py --once
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parent
DEFAULT_ENV_PATH = REPO_ROOT / "edge_client" / ".env"
DEFAULT_DB_PATH = REPO_ROOT / "edge_client" / "data" / "edge_buffer.db"
DEFAULT_SUGGESTIONS_DIR = REPO_ROOT / "edge_client" / "data" / "suggestions"
DEFAULT_OUTPUT_PATH = REPO_ROOT / "edge_client" / "data" / "latest_suggestion_preview.jpg"
DEFAULT_MULTICAM_OUTPUT_PATH = REPO_ROOT / "edge_client" / "data" / "latest_multicam_check.jpg"


def _safe_child_path(base_dir: Path, filename: str) -> Optional[Path]:
    base_resolved = base_dir.resolve()
    target = (base_resolved / Path(filename).name).resolve()
    if target.is_symlink() or base_resolved not in target.parents:
        return None
    return target


def _safe_existing_file_within(raw_path: str, allowed_roots: List[Path]) -> Optional[Path]:
    candidates: List[Path] = []
    raw_str = str(raw_path or "").strip()
    if not raw_str:
        return None
    candidates.append(Path(raw_str))
    # Traducir rutas escritas dentro del contenedor Docker (/app/...) al árbol local en el host
    if raw_str.startswith("/app/"):
        rel = raw_str[len("/app/") :].lstrip("/")
        if rel:
            for root in allowed_roots:
                candidates.append(root / rel)

    resolved_roots = [root.resolve() for root in allowed_roots]
    for candidate in candidates:
        if candidate.is_symlink():
            continue
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if not resolved.is_file():
            continue
        if any(root_res in resolved.parents for root_res in resolved_roots):
            return resolved
    return None


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (ValueError, TypeError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (ValueError, TypeError):
        return default


def load_suggested_events(
    db_path: Path = DEFAULT_DB_PATH,
    suggestions_dir: Path = DEFAULT_SUGGESTIONS_DIR,
) -> List[Dict[str, Any]]:
    """Combina eventos de SQLite WAL y de data/suggestions/ en orden más reciente primero."""
    merged: Dict[str, Dict[str, Any]] = {}
    db_file = Path(db_path)
    allowed_spool_roots = [REPO_ROOT / "edge_client", db_file.parent]

    if db_file.is_file() and not db_file.is_symlink():
        conn = sqlite3.connect(str(db_file), timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "pending_events" in tables:
                ev_rows = conn.execute(
                    "SELECT * FROM pending_events ORDER BY created_at DESC LIMIT 50"
                ).fetchall()
                for row in ev_rows:
                    ev_uuid = str(row["client_event_uuid"])
                    try:
                        bbox = json.loads(row["bbox_json"])
                        if not isinstance(bbox, list):
                            bbox = []
                    except Exception:
                        bbox = []
                    frames: List[Dict[str, Any]] = []
                    if "pending_frames" in tables:
                        fr_rows = conn.execute(
                            "SELECT * FROM pending_frames WHERE client_event_uuid = ? ORDER BY sequence_number ASC",
                            (ev_uuid,),
                        ).fetchall()
                        for fr in fr_rows:
                            safe_file = _safe_existing_file_within(
                                str(fr["local_file_path"]),
                                allowed_spool_roots,
                            )
                            frames.append(
                                {
                                    "sequence_number": _safe_int(fr["sequence_number"], 1),
                                    "file_path": str(safe_file) if safe_file else "",
                                    "captured_at": str(fr["captured_at"]),
                                    "person_present": bool(fr["person_present"]),
                                    "is_final": bool(fr["is_final"]),
                                    "status": str(fr["status"]),
                                    "bbox": bbox,
                                    "confidence": _safe_float(row["confidence"], 0.0),
                                }
                            )
                    merged[ev_uuid] = {
                        "client_event_uuid": ev_uuid,
                        "device_id": str(row["device_id"]),
                        "camera_channel": _safe_int(row["camera_channel"], 1),
                        "detected_at": str(row["detected_at"]),
                        "confidence": _safe_float(row["confidence"], 0.0),
                        "bbox": bbox,
                        "model": str(row["model_name"]),
                        "status": str(row["status"]),
                        "remote_event_id": row["remote_event_id"],
                        "frames": frames,
                    }
        finally:
            conn.close()

    sugg_path = Path(suggestions_dir)
    if sugg_path.is_dir() and not sugg_path.is_symlink():
        sugg_resolved = sugg_path.resolve()
        for ev_dir in sorted(sugg_path.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if ev_dir.is_symlink() or not ev_dir.is_dir():
                continue
            if sugg_resolved not in ev_dir.resolve().parents:
                continue
            meta_file = ev_dir / "meta.json"
            if meta_file.is_symlink() or not meta_file.is_file():
                continue
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
                if not isinstance(meta, dict):
                    continue
            except Exception:
                continue
            ev_uuid = str(meta.get("client_event_uuid") or ev_dir.name)
            sugg_frames: List[Dict[str, Any]] = []
            raw_frames = meta.get("frames", [])
            if not isinstance(raw_frames, list):
                raw_frames = []
            for fr in raw_frames:
                if not isinstance(fr, dict):
                    continue
                rel_name = str(fr.get("file", ""))
                safe_img = _safe_child_path(ev_dir, rel_name)
                if safe_img is not None and safe_img.is_file():
                    sugg_frames.append(
                        {
                            "sequence_number": _safe_int(fr.get("sequence_number", 1), 1),
                            "file_path": str(safe_img),
                            "captured_at": str(fr.get("captured_at", "")),
                            "person_present": bool(fr.get("person_present", True)),
                            "is_final": bool(fr.get("is_final", False)),
                            "status": "STORED_PREVIEW",
                            "bbox": fr.get("bbox") if isinstance(fr.get("bbox"), list) else (meta.get("bbox") or []),
                            "confidence": _safe_float(
                                fr.get("confidence") if fr.get("confidence") is not None else meta.get("confidence", 0.0),
                                0.0,
                            ),
                        }
                    )
            if ev_uuid in merged:
                if sugg_frames:
                    merged[ev_uuid]["frames"] = sugg_frames
            else:
                merged[ev_uuid] = {
                    "client_event_uuid": ev_uuid,
                    "device_id": str(meta.get("device_id", "edge-local")),
                    "camera_channel": _safe_int(meta.get("camera_channel", 1), 1),
                    "detected_at": str(meta.get("detected_at", "")),
                    "confidence": _safe_float(meta.get("confidence", 0.0), 0.0),
                    "bbox": meta.get("bbox") if isinstance(meta.get("bbox"), list) else [],
                    "model": str(meta.get("model", "yolo11n")),
                    "status": "LOCAL_SUGGESTION",
                    "remote_event_id": None,
                    "frames": sugg_frames,
                }

    events = list(merged.values())
    events.sort(key=lambda e: str(e.get("detected_at", "")), reverse=True)
    return events


def _fit_image(img: np.ndarray, target_w: int, target_h: int) -> np.ndarray:
    h, w = img.shape[:2]
    if h == 0 or w == 0:
        return np.zeros((target_h, target_w, 3), dtype=np.uint8)
    scale = min(target_w / w, target_h / h)
    new_w = max(1, int(w * scale))
    new_h = max(1, int(h * scale))
    resized = cv2.resize(img, (new_w, new_h))
    canvas = np.zeros((target_h, target_w, 3), dtype=np.uint8)
    x_off = (target_w - new_w) // 2
    y_off = (target_h - new_h) // 2
    canvas[y_off : y_off + new_h, x_off : x_off + new_w] = resized
    return canvas


def _draw_bbox_on_copy(img: np.ndarray, bbox: List[int], label: str, color: tuple = (0, 230, 120)) -> np.ndarray:
    out = img.copy()
    if len(bbox) == 4:
        h, w = out.shape[:2]
        x1, y1, x2, y2 = [int(v) for v in bbox]
        x1 = max(0, min(w - 1, x1))
        y1 = max(0, min(h - 1, y1))
        x2 = max(0, min(w - 1, x2))
        y2 = max(0, min(h - 1, y2))
        if x2 > x1 and y2 > y1:
            cv2.rectangle(out, (x1, y1), (x2, y2), color, 3)
            cv2.rectangle(out, (x1, max(0, y1 - 26)), (min(w - 1, x1 + 260), y1), color, -1)
            cv2.putText(out, label, (x1 + 6, max(18, y1 - 7)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (15, 15, 15), 2)
    return out


def mask_rtsp_url(source: Union[str, int]) -> str:
    """Enmascara credenciales en URLs RTSP/HTTP antes de registrarlas en pantalla o consola."""
    if isinstance(source, int):
        return f"webcam:{source}"
    return re.sub(r"(rtsp|https?)://([^:/@]+):([^@]+)@", r"\1://\2:***@", str(source))


def _strip_inline_comment(raw: Optional[str]) -> str:
    if raw is None:
        return ""
    cleaned = str(raw).strip()
    if " #" in cleaned:
        cleaned = cleaned.split(" #", 1)[0].strip()
    elif "\t#" in cleaned:
        cleaned = cleaned.split("\t#", 1)[0].strip()
    return cleaned


def load_edge_env(env_path: Optional[Path] = DEFAULT_ENV_PATH) -> Dict[str, str]:
    """Carga variables de edge_client/.env sin requerir python-dotenv (compatible Py3.9/3.11)."""
    merged: Dict[str, str] = dict(os.environ)
    if env_path is not None:
        target = Path(env_path)
        if target.is_file() and not target.is_symlink():
            for line in target.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                key, value = stripped.split("=", 1)
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                if key:
                    merged[key] = value
    return merged


def is_webcam_configured(env: Optional[Mapping[str, str]] = None) -> bool:
    source = load_edge_env() if env is None else env
    use_webcam = _strip_inline_comment(source.get("USE_WEBCAM", "")).lower()
    if use_webcam in {"1", "true", "yes", "on"}:
        return True
    host = _strip_inline_comment(source.get("RTSP_HOSTNAME", ""))
    user = _strip_inline_comment(source.get("RTSP_USER", ""))
    password = str(source.get("RTSP_PASS", "") or "").strip()
    return not bool(host and user and password)


def get_configured_channels(env: Optional[Mapping[str, str]] = None) -> List[int]:
    source = load_edge_env() if env is None else env
    raw_cams = _strip_inline_comment(source.get("RTSP_CAMS", ""))
    if raw_cams:
        cams = [int(c.strip()) for c in raw_cams.split(",") if c.strip().isdigit() and int(c.strip()) >= 1]
        if cams:
            return cams
    default_cam = max(1, _safe_int(_strip_inline_comment(source.get("RTSP_CAM", "1")), 1))
    return [default_cam]


def build_dahua_rtsp_url(
    channel: int,
    subtype: Optional[int] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Union[str, int]:
    source = load_edge_env() if env is None else env
    if is_webcam_configured(source):
        return max(0, _safe_int(_strip_inline_comment(source.get("WEBCAM_INDEX", "0")), 0))
    hostname = _strip_inline_comment(source.get("RTSP_HOSTNAME", ""))
    port = _safe_int(_strip_inline_comment(source.get("RTSP_PORT", "554")), 554)
    if port < 1 or port > 65535:
        port = 554
    user = quote(_strip_inline_comment(source.get("RTSP_USER", "")), safe="")
    password = quote(str(source.get("RTSP_PASS", "") or "").strip(), safe="")
    default_sub = _safe_int(
        _strip_inline_comment(source.get("RTSP_SUBTYPE_SUBSTREAM", source.get("RTSP_TYPE_VIDEO", "1"))),
        1,
    )
    resolved_sub = default_sub if subtype is None else int(subtype)
    host_part = hostname if (port == 554 or ":" in hostname) else f"{hostname}:{port}"
    return f"rtsp://{user}:{password}@{host_part}/cam/realmonitor?channel={max(1, int(channel))}&subtype={resolved_sub}"


def build_dahua_snapshot_url(
    channel: int,
    subtype: int = 1,
    env: Optional[Mapping[str, str]] = None,
) -> Optional[str]:
    source = load_edge_env() if env is None else env
    if is_webcam_configured(source):
        return None
    hostname = _strip_inline_comment(source.get("RTSP_HOSTNAME", ""))
    http_port = _safe_int(_strip_inline_comment(source.get("RTSP_HTTP_PORT", "80")), 80)
    if http_port < 1 or http_port > 65535:
        http_port = 80
    host_part = hostname if (http_port == 80 or ":" in hostname) else f"{hostname}:{http_port}"
    return f"http://{host_part}/cgi-bin/snapshot.cgi?channel={max(1, int(channel))}&subtype={int(subtype)}"


def fetch_http_snapshot(
    url: str,
    user: str,
    password: str,
    timeout: float = 3.0,
) -> Optional[np.ndarray]:
    if not url:
        return None
    passman = urllib.request.HTTPPasswordMgrWithDefaultRealm()
    passman.add_password(None, url, user, password)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPDigestAuthHandler(passman),
        urllib.request.HTTPBasicAuthHandler(passman),
    )
    try:
        with opener.open(url, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return None
            raw = resp.read()
        arr = np.frombuffer(raw, dtype=np.uint8)
        return cv2.imdecode(arr, cv2.IMREAD_COLOR)
    except Exception:
        return None


def _recent_human_channels(events: List[Dict[str, Any]], window_seconds: float = 20.0) -> Dict[int, float]:
    recent: Dict[int, float] = {}
    now_utc = datetime.now(timezone.utc)
    for ev in events:
        ch = _safe_int(ev.get("camera_channel", 0), 0)
        if ch <= 0 or ch in recent:
            continue
        raw_dt = str(ev.get("detected_at", "")).strip()
        if not raw_dt:
            continue
        try:
            dt = datetime.fromisoformat(raw_dt.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if (now_utc - dt).total_seconds() <= window_seconds:
                recent[ch] = _safe_float(ev.get("confidence", 0.0), 0.0)
        except Exception:
            continue
    return recent


def render_multicam_grid(
    frames_by_channel: Dict[int, Optional[np.ndarray]],
    channels: List[int],
    width: int = 840,
    height: int = 720,
    motion_channels: Optional[List[int]] = None,
    human_channels: Optional[Dict[int, float]] = None,
) -> np.ndarray:
    """Renderiza una cuadrícula multi-cámara (ej. 3x3 para 7 canales Dahua) con estado MOG2/HITL."""
    resolved_channels = list(channels) if channels else sorted(frames_by_channel.keys()) or [1]
    motion_set = set(motion_channels or [])
    human_map = human_channels or {}

    n = len(resolved_channels)
    cols = max(1, math.ceil(math.sqrt(n)))
    rows = max(1, math.ceil(n / cols))
    cell_w = max(160, width // cols)
    cell_h = max(120, height // rows)

    grid = np.full((height, width, 3), (18, 20, 26), dtype=np.uint8)
    font = cv2.FONT_HERSHEY_SIMPLEX

    for idx in range(rows * cols):
        r = idx // cols
        c = idx % cols
        x0 = c * cell_w
        y0 = r * cell_h
        cw = width - x0 if c == cols - 1 else cell_w
        ch_h = height - y0 if r == rows - 1 else cell_h

        if idx >= n:
            cell = np.full((ch_h, cw, 3), (22, 24, 30), dtype=np.uint8)
            cv2.rectangle(cell, (2, 2), (cw - 3, ch_h - 3), (40, 44, 54), 1)
            cv2.putText(
                cell,
                "CANAL LIBRE / RESERVADO",
                (max(12, cw // 2 - 95), ch_h // 2),
                font,
                0.45,
                (90, 98, 115),
                1,
            )
            grid[y0 : y0 + ch_h, x0 : x0 + cw] = cell
            continue

        ch_num = resolved_channels[idx]
        frame = frames_by_channel.get(ch_num)
        if frame is not None and isinstance(frame, np.ndarray) and frame.size > 0:
            cell = _fit_image(frame, cw, ch_h)
            res_txt = f"{frame.shape[1]}x{frame.shape[0]}"
            online = True
        else:
            cell = np.full((ch_h, cw, 3), (28, 31, 38), dtype=np.uint8)
            cv2.putText(
                cell,
                "CONECTANDO / SIN SENAL",
                (max(12, cw // 2 - 96), ch_h // 2 + 6),
                font,
                0.46,
                (140, 150, 170),
                1,
            )
            res_txt = "OFFLINE"
            online = False

        human_conf = human_map.get(ch_num)
        has_motion = ch_num in motion_set

        if human_conf is not None and human_conf > 0:
            border_color = (0, 235, 130)
            border_thick = 3
            header_bg = (16, 78, 44)
        elif has_motion:
            border_color = (0, 210, 255)
            border_thick = 2
            header_bg = (68, 52, 16)
        elif online:
            border_color = (62, 74, 92)
            border_thick = 1
            header_bg = (16, 20, 28)
        else:
            border_color = (50, 50, 90)
            border_thick = 1
            header_bg = (34, 20, 24)

        cv2.rectangle(cell, (0, 0), (cw, 26), header_bg, -1)
        cv2.putText(cell, f"Canal #{ch_num} ({res_txt})", (8, 18), font, 0.44, (235, 240, 248), 1)

        if human_conf is not None and human_conf > 0:
            tag = f"HUMANO {float(human_conf):.0%}"
            cv2.rectangle(cell, (0, ch_h - 24), (cw, ch_h), (0, 185, 95), -1)
            cv2.putText(cell, tag, (8, ch_h - 7), font, 0.48, (12, 18, 14), 2)
        elif has_motion:
            cv2.rectangle(cell, (0, ch_h - 22), (165, ch_h), (0, 180, 235), -1)
            cv2.putText(cell, "MOVIMIENTO MOG2", (6, ch_h - 6), font, 0.40, (15, 18, 22), 1)

        cv2.rectangle(cell, (0, 0), (cw - 1, ch_h - 1), border_color, border_thick)
        grid[y0 : y0 + ch_h, x0 : x0 + cw] = cell

    return grid


def _probe_single_channel(
    channel: int,
    env: Mapping[str, str],
    subtype: int = 1,
) -> Dict[str, Any]:
    rtsp_url = build_dahua_rtsp_url(channel=channel, subtype=subtype, env=env)
    masked_url = mask_rtsp_url(rtsp_url)
    os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|stimeout;3000000|rw_timeout;3000000"

    frame: Optional[np.ndarray] = None
    source_mode = "offline"

    cap: Optional[cv2.VideoCapture] = None
    try:
        if isinstance(rtsp_url, int):
            cap = cv2.VideoCapture(rtsp_url)
        else:
            backend = getattr(cv2, "CAP_FFMPEG", cv2.CAP_ANY)
            cap = cv2.VideoCapture(str(rtsp_url), backend)
            if hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC"):
                cap.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 3000)
            if hasattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC"):
                cap.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, 3000)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

        if cap is not None and cap.isOpened():
            for _ in range(3):
                ok, candidate = cap.read()
                if ok and candidate is not None and candidate.size > 0:
                    frame = candidate
                    source_mode = "webcam" if isinstance(rtsp_url, int) else "rtsp"
                    break
    finally:
        if cap is not None:
            cap.release()

    if frame is None and not isinstance(rtsp_url, int):
        snap_url = build_dahua_snapshot_url(channel=channel, subtype=subtype, env=env)
        user = _strip_inline_comment(env.get("RTSP_USER", ""))
        password = str(env.get("RTSP_PASS", "") or "").strip()
        if snap_url and user and password:
            snap_frame = fetch_http_snapshot(snap_url, user=user, password=password, timeout=3.0)
            if snap_frame is not None and snap_frame.size > 0:
                frame = snap_frame
                source_mode = "http-snapshot"

    resolution = f"{frame.shape[1]}x{frame.shape[0]}" if frame is not None else "0x0"
    return {
        "channel": channel,
        "online": frame is not None,
        "source_mode": source_mode,
        "resolution": resolution,
        "masked_url": masked_url,
        "frame": frame,
    }


def check_configured_cameras(
    env_path: Path = DEFAULT_ENV_PATH,
    output_path: Path = DEFAULT_MULTICAM_OUTPUT_PATH,
    subtype: int = 1,
) -> List[Dict[str, Any]]:
    """Prueba conectividad RTSP + CGI HTTP en paralelo sobre los canales configurados y guarda captura."""
    env = load_edge_env(env_path)
    channels = [max(0, _safe_int(env.get("WEBCAM_INDEX", "0"), 0)) or 1] if is_webcam_configured(env) else get_configured_channels(env)

    results: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, min(8, len(channels)))) as pool:
        futures = [pool.submit(_probe_single_channel, ch, env, subtype) for ch in channels]
        for fut in futures:
            results.append(fut.result())

    results.sort(key=lambda r: r["channel"])
    frames_by_channel = {r["channel"]: r["frame"] for r in results}
    grid = render_multicam_grid(frames_by_channel, channels=channels, width=1280, height=720)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(output_path), grid)
    return results


class _CameraStreamWorker:
    """Lector ligero en hilo para un canal Dahua (subtype=1) con detector MOG2."""

    def __init__(self, channel: int, env: Mapping[str, str], motion_min_area: int = 1500) -> None:
        self.channel = channel
        self._env = dict(env)
        self._motion_min_area = motion_min_area
        self._rtsp_url = build_dahua_rtsp_url(channel=channel, subtype=1, env=self._env)
        self._snap_url = build_dahua_snapshot_url(channel=channel, subtype=1, env=self._env)
        self._user = _strip_inline_comment(self._env.get("RTSP_USER", ""))
        self._password = str(self._env.get("RTSP_PASS", "") or "").strip()
        self._bg_sub = cv2.createBackgroundSubtractorMOG2(history=300, varThreshold=25, detectShadows=True)
        self._lock = threading.Lock()
        self._latest_frame: Optional[np.ndarray] = None
        self._motion_active = False
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"preview-cam-{self.channel}")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def get_snapshot(self) -> Tuple[Optional[np.ndarray], bool]:
        with self._lock:
            frame = None if self._latest_frame is None else self._latest_frame.copy()
            return frame, self._motion_active

    def _apply_motion(self, frame: np.ndarray) -> Tuple[np.ndarray, bool]:
        annotated = frame.copy()
        mask = self._bg_sub.apply(frame)
        _, mask = cv2.threshold(mask, 200, 255, cv2.THRESH_BINARY)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        moving = False
        for c in contours:
            if cv2.contourArea(c) >= self._motion_min_area:
                moving = True
                x, y, w, h = cv2.boundingRect(c)
                cv2.rectangle(annotated, (x, y), (x + w, y + h), (0, 230, 120), 2)
        return annotated, moving

    def _run(self) -> None:
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|stimeout;4000000|rw_timeout;4000000"
        cap: Optional[cv2.VideoCapture] = None
        failures = 0
        try:
            while not self._stop_event.is_set():
                if cap is None or not cap.isOpened():
                    if cap is not None:
                        cap.release()
                    backend = getattr(cv2, "CAP_FFMPEG", cv2.CAP_ANY)
                    cap = (
                        cv2.VideoCapture(self._rtsp_url)
                        if isinstance(self._rtsp_url, int)
                        else cv2.VideoCapture(str(self._rtsp_url), backend)
                    )
                    if hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC"):
                        cap.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 4000)
                    if hasattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC"):
                        cap.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, 4000)
                    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

                frame: Optional[np.ndarray] = None
                if cap is not None and cap.isOpened():
                    ok, candidate = cap.read()
                    if ok and candidate is not None and candidate.size > 0:
                        frame = candidate
                        failures = 0
                    else:
                        failures += 1
                else:
                    failures += 1

                if frame is None and failures >= 5 and self._snap_url and self._user and self._password:
                    frame = fetch_http_snapshot(self._snap_url, user=self._user, password=self._password, timeout=2.5)
                    if failures >= 12 and cap is not None:
                        cap.release()
                        cap = None
                        failures = 0

                if frame is not None:
                    annotated, moving = self._apply_motion(frame)
                    with self._lock:
                        self._latest_frame = annotated
                        self._motion_active = moving
                    time.sleep(0.05)
                else:
                    time.sleep(0.4)
        finally:
            if cap is not None:
                cap.release()


class _MultiCamManager:
    def __init__(self, env_path: Path = DEFAULT_ENV_PATH) -> None:
        self.env = load_edge_env(env_path)
        self.channels = [1] if is_webcam_configured(self.env) else get_configured_channels(self.env)
        min_area = max(200, _safe_int(self.env.get("MOTION_MIN_AREA", "1500"), 1500))
        self.workers = {ch: _CameraStreamWorker(ch, self.env, motion_min_area=min_area) for ch in self.channels}
        self._active = False

    def start(self) -> None:
        if self._active:
            return
        self._active = True
        for worker in self.workers.values():
            worker.start()

    def stop(self) -> None:
        if not self._active:
            return
        self._active = False
        for worker in self.workers.values():
            worker.stop()

    def render_panel(
        self,
        events: List[Dict[str, Any]],
        width: int = 840,
        height: int = 720,
    ) -> np.ndarray:
        frames: Dict[int, Optional[np.ndarray]] = {}
        motion_channels: List[int] = []
        for ch, worker in self.workers.items():
            frame, moving = worker.get_snapshot()
            frames[ch] = frame
            if moving:
                motion_channels.append(ch)
        human_channels = _recent_human_channels(events)
        return render_multicam_grid(
            frames_by_channel=frames,
            channels=self.channels,
            width=width,
            height=height,
            motion_channels=motion_channels,
            human_channels=human_channels,
        )


def render_suggestion_dashboard_frame(
    events: List[Dict[str, Any]],
    event_idx: int = 0,
    frame_idx: int = 0,
    live_frame: Optional[np.ndarray] = None,
    status_msg: str = "",
    multicam_panel: Optional[np.ndarray] = None,
) -> np.ndarray:
    """Construye el lienzo BGR (1280x720) con evidencia sugerida por edge_client."""
    width, height = 1280, 720
    view_w = 840
    canvas = np.full((height, width, 3), (24, 26, 32), dtype=np.uint8)
    font = cv2.FONT_HERSHEY_SIMPLEX

    if multicam_panel is not None:
        left_panel = _fit_image(multicam_panel, view_w, height)
        cv2.rectangle(left_panel, (0, 0), (view_w, 34), (16, 34, 52), -1)
        cv2.putText(
            left_panel,
            "MOSAICO DAHUA EN VIVO (MOG2) - [M] Salir Mosaico | [W] Webcam",
            (14, 23),
            font,
            0.52,
            (120, 230, 255),
            1,
        )
        canvas[:, :view_w] = left_panel
    elif live_frame is not None:
        left_panel = _fit_image(live_frame, view_w, height)
        cv2.rectangle(left_panel, (0, 0), (view_w, 42), (16, 48, 32), -1)
        cv2.putText(
            left_panel,
            "MODO WEBCAM EN VIVO (MOG2) - Presiona [D] para crear sugerencia de prueba",
            (14, 28),
            font,
            0.56,
            (120, 255, 170),
            2,
        )
        canvas[:, :view_w] = left_panel
    elif events:
        idx = event_idx % len(events)
        ev = events[idx]
        frames = ev.get("frames") or []
        img_to_show: Optional[np.ndarray] = None
        cur_frame_meta: Dict[str, Any] = {}

        if frames:
            f_idx = frame_idx % len(frames)
            cur_frame_meta = frames[f_idx]
            f_path = Path(str(cur_frame_meta.get("file_path", "")))
            if f_path.is_file():
                img_to_show = cv2.imread(str(f_path))

        if img_to_show is not None:
            bbox = cur_frame_meta.get("bbox") or ev.get("bbox") or []
            conf = cur_frame_meta.get("confidence") or ev.get("confidence") or 0.0
            present = cur_frame_meta.get("person_present", True)
            box_color = (0, 230, 120) if present else (0, 165, 255)
            tag = f"PERSONA {float(conf):.0%}" if present else "SALIO DEL CUADRO"
            annotated = _draw_bbox_on_copy(img_to_show, bbox, tag, color=box_color)
            left_panel = _fit_image(annotated, view_w, height)
        else:
            left_panel = np.full((height, view_w, 3), (32, 35, 42), dtype=np.uint8)
            cv2.putText(
                left_panel,
                "JPEG eliminado del spool tras sincronizar con central_server",
                (90, height // 2),
                font,
                0.7,
                (180, 190, 210),
                2,
            )

        cv2.rectangle(left_panel, (0, 0), (view_w, 42), (14, 18, 26), -1)
        seq_txt = (
            f"Frame {cur_frame_meta.get('sequence_number', 0)}/{len(frames)}"
            if frames
            else "Sin frames locales"
        )
        cv2.putText(
            left_panel,
            f"SUGERENCIA EDGE | Canal #{ev.get('camera_channel')} | {seq_txt}",
            (14, 28),
            font,
            0.62,
            (90, 230, 255),
            2,
        )
        canvas[:, :view_w] = left_panel
    else:
        cv2.rectangle(canvas, (20, 20), (view_w - 20, height - 20), (45, 50, 60), 2)
        cv2.putText(
            canvas,
            "Sin eventos sugeridos aun en edge_buffer.db",
            (130, height // 2 - 20),
            font,
            0.85,
            (220, 225, 235),
            2,
        )
        cv2.putText(
            canvas,
            "Ejecuta edge_client o presiona [W] (Webcam) / [D] (Simular evento)",
            (75, height // 2 + 25),
            font,
            0.6,
            (140, 180, 255),
            1,
        )

    # Panel lateral derecho con metadatos HITL
    sx = view_w + 20
    cv2.line(canvas, (view_w, 0), (view_w, height), (55, 60, 72), 2)
    cv2.putText(canvas, "REC-CAM EDGE INSPECTOR", (sx, 40), font, 0.72, (255, 255, 255), 2)
    cv2.putText(canvas, "Cola sugerida para revision HITL", (sx, 68), font, 0.5, (150, 175, 210), 1)
    cv2.line(canvas, (sx, 84), (width - 20, 84), (55, 60, 72), 1)

    y = 120
    if events:
        idx = event_idx % len(events)
        ev = events[idx]
        frames = ev.get("frames") or []
        cur_frame = frames[frame_idx % len(frames)] if frames else {}
        lines = [
            (f"Eventos en cola/historial: {idx + 1} de {len(events)}", (120, 230, 255)),
            (f"UUID: {str(ev.get('client_event_uuid', ''))[:24]}", (220, 225, 235)),
            (f"Dispositivo: {ev.get('device_id', '')}", (200, 205, 215)),
            (f"Canal Camara: #{ev.get('camera_channel', 1)}", (200, 205, 215)),
            (f"Estado SQLite: {ev.get('status', 'N/A')}", (130, 255, 160)),
            (f"Modelo: {ev.get('model', 'yolo11n')}", (200, 205, 215)),
            (f"Confianza: {_safe_float(ev.get('confidence'), 0.0):.1%}", (120, 255, 180)),
            (f"Detectado: {str(ev.get('detected_at', ''))[:19]}", (200, 205, 215)),
            (f"Frames capturados: {len(frames)}", (200, 205, 215)),
            (
                f"Persona presente: {'SI' if cur_frame.get('person_present', True) else 'NO (Salio)'}",
                (120, 255, 180) if cur_frame.get("person_present", True) else (0, 180, 255),
            ),
            (
                f"Frame final (is_final): {'SI' if cur_frame.get('is_final', False) else 'NO'}",
                (200, 205, 215),
            ),
        ]
        for text, color in lines:
            cv2.putText(canvas, text, (sx, y), font, 0.52, color, 1)
            y += 32
    else:
        cv2.putText(canvas, "Eventos: 0", (sx, y), font, 0.58, (180, 190, 205), 1)
        y += 40

    if status_msg:
        cv2.putText(canvas, status_msg[:44], (sx, height - 180), font, 0.48, (100, 220, 255), 1)

    controls = [
        "Controles:",
        "[N] Siguiente evento   [P] Anterior",
        "[SPACE] Pausar/Reproducir rafaga 15s",
        "[M] Mosaico Dahua      [W] Webcam",
        "[D] Crear demo         [R] Recargar",
        "[Q] Salir",
    ]
    cy = height - 148
    for idx_c, ctrl in enumerate(controls):
        col = (255, 255, 255) if idx_c == 0 else (165, 175, 195)
        cv2.putText(canvas, ctrl, (sx, cy), font, 0.45, col, 1)
        cy += 23

    return canvas


def create_demo_suggestion_event(
    suggestions_dir: Path = DEFAULT_SUGGESTIONS_DIR,
    live_frame: Optional[np.ndarray] = None,
) -> str:
    """Genera una sugerencia de ejemplo desde la webcam o cuadro sintético para inspección."""
    ev_uuid = f"demo-{uuid.uuid4().hex[:12]}"
    ev_dir = suggestions_dir / ev_uuid
    ev_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).isoformat()

    if live_frame is not None:
        base = cv2.resize(live_frame, (640, 480))
    else:
        base = np.full((480, 640, 3), (38, 44, 54), dtype=np.uint8)
        cv2.rectangle(base, (220, 90), (410, 430), (70, 170, 120), -1)
        cv2.circle(base, (315, 135), 35, (210, 190, 170), -1)

    ok, encoded = cv2.imencode(".jpg", base)
    if ok:
        (ev_dir / "frame_01.jpg").write_bytes(encoded.tobytes())

    meta = {
        "client_event_uuid": ev_uuid,
        "device_id": "dev-mac-webcam-001",
        "camera_channel": 1,
        "detected_at": now,
        "confidence": 0.91,
        "bbox": [210, 80, 420, 440],
        "model": "yolo11n",
        "frames": [
            {
                "sequence_number": 1,
                "file": "frame_01.jpg",
                "captured_at": now,
                "person_present": True,
                "is_final": True,
                "bbox": [210, 80, 420, 440],
                "confidence": 0.91,
            }
        ],
    }
    (ev_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return ev_uuid


def build_edge_base_url(
    host: str = "localhost",
    port: int = 8001,
    url: Optional[str] = None,
) -> str:
    """Construye la URL base HTTP del servicio edge_client sin credenciales."""
    if url and str(url).strip():
        clean = str(url).strip().rstrip("/")
        if not clean.startswith(("http://", "https://")):
            clean = f"http://{clean}"
        return clean

    clean_host = (host or "localhost").strip()
    if clean_host.startswith(("http://", "https://")):
        return clean_host.rstrip("/")
    clean_host = clean_host.rstrip("/")
    if ":" in clean_host and not clean_host.startswith("["):
        clean_host = f"[{clean_host}]"
    return f"http://{clean_host}:{int(port)}"


_DIRECT_HTTP_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _build_diag_headers(token: Optional[str] = None, accept: str = "application/json") -> Dict[str, str]:
    headers: Dict[str, str] = {"Accept": accept}
    if token and str(token).strip():
        headers["X-Diagnostics-Token"] = str(token).strip()
    return headers


def fetch_edge_json(
    url: str,
    token: Optional[str] = None,
    timeout: float = 3.0,
) -> Tuple[int, Optional[Dict[str, Any]], Optional[str]]:
    """Realiza un GET HTTP con stdlib y decodifica JSON incluso en HTTP 503/401."""
    req = urllib.request.Request(
        url,
        headers=_build_diag_headers(token=token, accept="application/json"),
        method="GET",
    )
    try:
        with _DIRECT_HTTP_OPENER.open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            raw = resp.read().decode("utf-8", errors="replace")
            payload = json.loads(raw) if raw.strip() else {}
            return status, payload if isinstance(payload, dict) else {"data": payload}, None
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception:
            raw = ""
        parsed: Optional[Dict[str, Any]] = None
        if raw.strip():
            try:
                loaded = json.loads(raw)
                if isinstance(loaded, dict):
                    parsed = loaded
            except ValueError:
                parsed = None
        return int(exc.code), parsed, f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return 0, None, str(exc)


def fetch_edge_health(
    base_url: str,
    timeout: float = 3.0,
) -> Tuple[int, Optional[Dict[str, Any]], Optional[str]]:
    """Consulta GET /health (Etapa 1)."""
    return fetch_edge_json(f"{base_url.rstrip('/')}/health", timeout=timeout)


def fetch_edge_activity(
    base_url: str,
    token: Optional[str] = None,
    since_id: int = 0,
    limit: int = 50,
    timeout: float = 3.0,
) -> Tuple[int, Optional[Dict[str, Any]], Optional[str]]:
    """Consulta GET /api/diagnostics/activity (Etapa 2)."""
    target = f"{base_url.rstrip('/')}/api/diagnostics/activity?since_id={int(since_id)}&limit={int(limit)}"
    return fetch_edge_json(target, token=token, timeout=timeout)


def fetch_edge_queue(
    base_url: str,
    token: Optional[str] = None,
    limit: int = 30,
    timeout: float = 3.0,
) -> Tuple[int, Optional[Dict[str, Any]], Optional[str]]:
    """Consulta GET /api/diagnostics/queue (Etapa 3)."""
    target = f"{base_url.rstrip('/')}/api/diagnostics/queue?limit={int(limit)}"
    return fetch_edge_json(target, token=token, timeout=timeout)


def fetch_event_snapshot(
    base_url: str,
    event_uuid_or_path: str,
    token: Optional[str] = None,
    timeout: float = 3.0,
) -> Optional[np.ndarray]:
    """Descarga y decodifica el snapshot JPEG remoto de un evento."""
    clean_ref = str(event_uuid_or_path or "").strip()
    if not clean_ref:
        return None
    if clean_ref.startswith("/"):
        target = f"{base_url.rstrip('/')}{clean_ref}"
    else:
        target = f"{base_url.rstrip('/')}/api/diagnostics/events/{quote(clean_ref, safe='')}/snapshot.jpg"

    req = urllib.request.Request(
        target,
        headers=_build_diag_headers(token=token, accept="image/jpeg,*/*"),
        method="GET",
    )
    try:
        with _DIRECT_HTTP_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read()
        if not raw:
            return None
        arr = np.frombuffer(raw, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        return img
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def _collect_snapshot_candidates(
    activity: Mapping[str, Any],
    queue: Mapping[str, Any],
    selected_event_uuid: Optional[str] = None,
) -> List[Tuple[str, str]]:
    """Ordena candidatos (uuid, url_or_uuid) para obtener la evidencia visual mas relevante."""
    candidates: List[Tuple[str, str]] = []
    seen: set[str] = set()

    def _add(ev_uuid: str, ref: str) -> None:
        if ev_uuid and ev_uuid not in seen:
            seen.add(ev_uuid)
            candidates.append((ev_uuid, ref))

    if selected_event_uuid:
        _add(selected_event_uuid, selected_event_uuid)

    for ev in queue.get("events", []) or []:
        if not isinstance(ev, Mapping):
            continue
        ev_uuid = str(ev.get("client_event_uuid") or "").strip()
        if not ev_uuid:
            continue
        if ev.get("has_snapshot") or ev.get("snapshot_url"):
            _add(ev_uuid, str(ev.get("snapshot_url") or ev_uuid))

    items = list(activity.get("items", []) or [])
    for item in reversed(items):
        if not isinstance(item, Mapping):
            continue
        details = item.get("details")
        if not isinstance(details, Mapping):
            continue
        ev_uuid = str(details.get("client_event_uuid") or "").strip()
        if ev_uuid:
            _add(ev_uuid, str(details.get("snapshot_url") or ev_uuid))

    return candidates


def run_field_diagnostic_report(
    base_url: str,
    token: Optional[str] = None,
    selected_event_uuid: Optional[str] = None,
    since_id: int = 0,
    activity_limit: int = 50,
    queue_limit: int = 30,
    timeout: float = 3.0,
) -> Dict[str, Any]:
    """Ejecuta las 3 etapas de diagnostico remoto contra edge_client."""
    clean_base = base_url.rstrip("/")
    h_code, health_data, h_err = fetch_edge_health(clean_base, timeout=timeout)
    a_code, act_data, a_err = fetch_edge_activity(
        clean_base,
        token=token,
        since_id=since_id,
        limit=activity_limit,
        timeout=timeout,
    )
    q_code, queue_data, q_err = fetch_edge_queue(
        clean_base,
        token=token,
        limit=queue_limit,
        timeout=timeout,
    )

    reachable = h_code > 0 and isinstance(health_data, dict)
    health_payload = health_data or {}
    activity_payload = act_data or {"latest_seq_id": 0, "items": []}
    queue_payload = queue_data or {"central": {}, "queue_summary": {}, "events": []}

    snapshot_img: Optional[np.ndarray] = None
    snapshot_uuid: Optional[str] = None
    if reachable:
        for ev_uuid, ref in _collect_snapshot_candidates(
            activity_payload,
            queue_payload,
            selected_event_uuid=selected_event_uuid,
        ):
            img = fetch_event_snapshot(clean_base, ref, token=token, timeout=timeout)
            if img is not None:
                snapshot_img = img
                snapshot_uuid = ev_uuid
                break

    error_msg: Optional[str] = None
    if not reachable:
        error_msg = h_err or "Sin respuesta de /health"
    elif a_code == 401 or q_code == 401:
        error_msg = "HTTP 401: X-Diagnostics-Token requerido o invalido"
    elif a_code == 403 or q_code == 403:
        error_msg = "HTTP 403: Endpoints de diagnostico deshabilitados en edge_client"

    return {
        "base_url": clean_base,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reachable": reachable,
        "error": error_msg,
        "health_status_code": h_code,
        "activity_status_code": a_code,
        "queue_status_code": q_code,
        "health": health_payload,
        "activity": activity_payload,
        "queue": queue_payload,
        "snapshot_image": snapshot_img,
        "snapshot_event_uuid": snapshot_uuid,
    }


def _short_hhmmss(iso_ts: Any) -> str:
    raw = str(iso_ts or "").strip()
    if "T" in raw:
        tail = raw.split("T", 1)[1]
        return tail[:8]
    return raw[:8] or "--:--:--"


def _extract_yolo_status(models: Mapping[str, Any]) -> Any:
    if "yolo" in models:
        return models.get("yolo")
    if "human_detect" in models:
        return models.get("human_detect")
    return "-"


def format_diagnostic_report_text(
    report: Mapping[str, Any],
    base_url: Optional[str] = None,
) -> str:
    """Genera el reporte textual de 3 etapas para inspeccion CLI en campo."""
    target = base_url or str(report.get("base_url") or "http://localhost:8001")
    health = report.get("health") if isinstance(report.get("health"), Mapping) else {}
    activity = report.get("activity") if isinstance(report.get("activity"), Mapping) else {}
    queue = report.get("queue") if isinstance(report.get("queue"), Mapping) else {}

    lines: List[str] = [
        f"=== REC-CAM DIAGNOSTICO DE CAMPO -> {target} ===",
        f"Verificado: {report.get('checked_at', '-')}",
    ]
    if report.get("error"):
        lines.append(f"[AVISO] {report['error']}")

    lines.append("")
    lines.append("ETAPA 1 — HEALTH Y CONFIGURACION")
    if not report.get("reachable"):
        lines.append(f"  Estado API: INACCESIBLE (HTTP {report.get('health_status_code', 0)})")
    else:
        healthy = bool(health.get("status"))
        status_label = "HEALTHY" if healthy else f"DEGRADADO (HTTP {report.get('health_status_code', 503)})"
        lines.append(
            f"  Estado: {status_label} | Dispositivo: {health.get('device_id', '-')} "
            f"| Modo: {health.get('mode', '-')} | Uptime: {health.get('uptime_seconds', 0)}s"
        )
        cfg = health.get("config_summary") if isinstance(health.get("config_summary"), Mapping) else {}
        lines.append(
            f"  Config: host={cfg.get('rtsp_host', '-')} | canales={cfg.get('channels', [])} "
            f"| modelo={cfg.get('model', '-')} (conf={cfg.get('conf_threshold', '-')}) "
            f"| rafaga={cfg.get('burst_duration_seconds', '-')}s@{cfg.get('burst_fps', '-')}fps"
        )
        svcs = health.get("services") if isinstance(health.get("services"), Mapping) else {}
        models = health.get("models") if isinstance(health.get("models"), Mapping) else {}
        tel = health.get("telemetry") if isinstance(health.get("telemetry"), Mapping) else {}
        lines.append(
            f"  Servicios: local_db={svcs.get('local_db', '-')} | spool={svcs.get('spool_storage', '-')} "
            f"| yolo={_extract_yolo_status(models)}"
        )
        lines.append(
            f"  Hardware: CPU={tel.get('cpu_percent', '-')}% | RAM={tel.get('ram_percent', '-')}% "
            f"| Temp={tel.get('cpu_temp_c', '-')}C"
        )
        cams = health.get("cameras") or []
        if cams:
            cam_parts = [
                f"cam_{c.get('channel')}={'ONLINE' if c.get('online') else 'OFFLINE'}"
                for c in cams
                if isinstance(c, Mapping)
            ]
            lines.append("  Camaras: " + " | ".join(cam_parts))

    lines.append("")
    lines.append("ETAPA 2 — ACTIVIDAD EN VIVO (WALK-TEST)")
    items = activity.get("items") or []
    if report.get("activity_status_code") == 401:
        lines.append("  Error HTTP 401: token invalido o faltante (--token).")
    elif not items:
        lines.append("  Sin eventos recientes en el ring-buffer. Camina frente a una camara configurada.")
    else:
        for item in items[-20:]:
            if not isinstance(item, Mapping):
                continue
            ts = _short_hhmmss(item.get("timestamp"))
            lines.append(f"  [{ts}] #{item.get('seq_id', '?')} {item.get('summary', '')}")

    lines.append("")
    lines.append("ETAPA 3 — CONEXION CENTRAL Y COLA OFFLINE")
    if report.get("queue_status_code") == 401:
        lines.append("  Error HTTP 401: token invalido o faltante (--token).")
    else:
        central = queue.get("central") if isinstance(queue.get("central"), Mapping) else {}
        qs = queue.get("queue_summary") if isinstance(queue.get("queue_summary"), Mapping) else {}
        c_state = "OK" if central.get("reachable") else "SIN CONEXION"
        lines.append(
            f"  Central: {central.get('url', '-')} | Estado: {c_state} "
            f"| HTTP: {central.get('last_status_code', '-')} | Error: {central.get('last_error') or '-'}"
        )
        lines.append(
            f"  Cola SQLite: pending_create={qs.get('pending_create', 0)} "
            f"| synced_event={qs.get('synced_event', 0)} | failed={qs.get('failed', 0)} "
            f"| completed={qs.get('completed', 0)} | frames_pend={qs.get('pending_frames', 0)} "
            f"| spool={qs.get('spool_size_mb', 0)}/{qs.get('max_spool_size_mb', 0)} MB"
        )
        events = queue.get("events") or []
        if not events:
            lines.append("  Eventos en cola: ninguno")
        else:
            for ev in events[:12]:
                if not isinstance(ev, Mapping):
                    continue
                lines.append(
                    f"  - {ev.get('client_event_uuid')} | cam_{ev.get('camera_channel')} "
                    f"| conf={ev.get('confidence')} | status={ev.get('status')} "
                    f"| frames={ev.get('frames_pending', 0)}/{ev.get('frames_total', 0)} "
                    f"| err={ev.get('last_error') or '-'}"
                )

    return "\n".join(lines)


def _draw_panel_box(
    canvas: np.ndarray,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    title: str,
    accent: Tuple[int, int, int] = (75, 130, 210),
) -> None:
    cv2.rectangle(canvas, (x1, y1), (x2, y2), (28, 34, 46), -1)
    cv2.rectangle(canvas, (x1, y1), (x2, y2), (58, 68, 88), 1)
    cv2.rectangle(canvas, (x1, y1), (x2, y1 + 30), (36, 44, 58), -1)
    cv2.line(canvas, (x1, y1 + 30), (x2, y1 + 30), accent, 2)
    cv2.putText(canvas, title[:48], (x1 + 10, y1 + 21), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (235, 240, 248), 1)


def _fit_image_into_box(img: np.ndarray, box_w: int, box_h: int) -> np.ndarray:
    canvas = np.full((box_h, box_w, 3), 16, dtype=np.uint8)
    if img is None or img.size == 0:
        return canvas
    ih, iw = img.shape[:2]
    scale = min(box_w / max(1, iw), box_h / max(1, ih))
    nw = max(1, int(round(iw * scale)))
    nh = max(1, int(round(ih * scale)))
    resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA)
    ox = (box_w - nw) // 2
    oy = (box_h - nh) // 2
    canvas[oy : oy + nh, ox : ox + nw] = resized
    return canvas


def _activity_color(ev_type: str, summary: str) -> Tuple[int, int, int]:
    t = str(ev_type or "").upper()
    if t == "HUMAN_DETECTED":
        return (90, 235, 140)
    if t == "BURST_COMPLETED":
        return (240, 210, 95)
    if t == "MOTION_DETECTED":
        return (75, 195, 250)
    if t == "YOLO_NO_HUMAN":
        return (180, 188, 204)
    if t == "CENTRAL_SYNC":
        low = summary.lower()
        return (95, 105, 245) if ("error" in low or "fail" in low or "404" in low or "5" in low) else (95, 225, 150)
    if t == "CAMERA_STATUS":
        return (80, 110, 245) if "OFFLINE" in summary.upper() else (120, 200, 250)
    return (210, 215, 225)


def render_field_diagnostic_frame(
    report: Mapping[str, Any],
    base_url: str = "http://localhost:8001",
    event_idx: int = 0,
    status_msg: str = "",
    width: int = 1280,
    height: int = 720,
) -> np.ndarray:
    """Renderiza el tablero OpenCV de 3 etapas para tecnico de campo."""
    canvas = np.full((height, width, 3), (18, 22, 30), dtype=np.uint8)
    font = cv2.FONT_HERSHEY_SIMPLEX

    health = report.get("health") if isinstance(report.get("health"), Mapping) else {}
    activity = report.get("activity") if isinstance(report.get("activity"), Mapping) else {}
    queue = report.get("queue") if isinstance(report.get("queue"), Mapping) else {}
    reachable = bool(report.get("reachable"))
    healthy = bool(health.get("status"))

    # Header bar
    cv2.rectangle(canvas, (0, 0), (width, 56), (26, 32, 44), -1)
    cv2.line(canvas, (0, 56), (width, 56), (62, 74, 96), 1)
    cv2.putText(canvas, f"REC-CAM DIAGNOSTICO DE CAMPO  |  {base_url}", (16, 26), font, 0.62, (240, 245, 255), 2)
    cv2.putText(
        canvas,
        "Etapa 1: Health/Config   |   Etapa 2: Walk-Test en Vivo   |   Etapa 3: Central y Cola",
        (16, 47),
        font,
        0.43,
        (165, 180, 205),
        1,
    )

    if not reachable:
        badge_txt, badge_col = "EDGE OFFLINE", (70, 75, 225)
    elif healthy:
        badge_txt, badge_col = "EDGE HEALTHY", (60, 175, 85)
    else:
        badge_txt, badge_col = "EDGE DEGRADADO", (50, 155, 235)
    cv2.rectangle(canvas, (width - 180, 12), (width - 16, 44), badge_col, -1)
    cv2.putText(canvas, badge_txt, (width - 168, 33), font, 0.50, (255, 255, 255), 1)

    # Left Column: Etapa 1 (top) + Etapa 3 (bottom)
    _draw_panel_box(canvas, 14, 66, 424, 366, "ETAPA 1: HEALTH & HARDWARE", accent=(80, 185, 245))
    if not reachable:
        cv2.putText(canvas, "No hay respuesta de /health", (26, 122), font, 0.52, (95, 105, 245), 1)
        err = str(report.get("error") or "Verifica IP/puerto y red local")
        cv2.putText(canvas, err[:44], (26, 150), font, 0.44, (200, 205, 215), 1)
    else:
        cfg = health.get("config_summary") if isinstance(health.get("config_summary"), Mapping) else {}
        svcs = health.get("services") if isinstance(health.get("services"), Mapping) else {}
        models = health.get("models") if isinstance(health.get("models"), Mapping) else {}
        tel = health.get("telemetry") if isinstance(health.get("telemetry"), Mapping) else {}
        left_lines = [
            (f"Device: {health.get('device_id', '-')}  ({health.get('mode', '-')})", (230, 238, 248)),
            (f"Uptime: {health.get('uptime_seconds', 0)}s   Host RTSP: {cfg.get('rtsp_host', '-')}", (195, 205, 220)),
            (f"Canales: {cfg.get('channels', [])}", (195, 205, 220)),
            (f"Modelo: {cfg.get('model', '-')}  Conf >= {cfg.get('conf_threshold', '-')}", (195, 205, 220)),
            (f"Rafaga: {cfg.get('burst_duration_seconds', '-')}s @ {cfg.get('burst_fps', '-')} FPS", (195, 205, 220)),
            (
                f"DB: {svcs.get('local_db', '-')}  Spool: {svcs.get('spool_storage', '-')}  YOLO: {_extract_yolo_status(models)}",
                (140, 225, 165),
            ),
            (
                f"CPU: {tel.get('cpu_percent', '-')}%  RAM: {tel.get('ram_percent', '-')}%  Temp: {tel.get('cpu_temp_c', '-')}C",
                (140, 210, 245),
            ),
        ]
        ly = 118
        for txt, col in left_lines:
            cv2.putText(canvas, txt[:48], (24, ly), font, 0.44, col, 1)
            ly += 24

        cams = health.get("cameras") or []
        cv2.putText(canvas, "Estado de camaras:", (24, ly + 4), font, 0.44, (220, 225, 235), 1)
        cy_cam = ly + 14
        cx_cam = 24
        for cam in cams[:8]:
            if not isinstance(cam, Mapping):
                continue
            is_on = bool(cam.get("online"))
            pill_col = (55, 155, 80) if is_on else (60, 70, 175)
            lbl = f"CAM {cam.get('channel')}: {'ON' if is_on else 'OFF'}"
            cv2.rectangle(canvas, (cx_cam, cy_cam), (cx_cam + 92, cy_cam + 24), pill_col, -1)
            cv2.putText(canvas, lbl, (cx_cam + 6, cy_cam + 16), font, 0.42, (255, 255, 255), 1)
            cx_cam += 98
            if cx_cam + 92 > 416:
                cx_cam = 24
                cy_cam += 30

    _draw_panel_box(canvas, 14, 376, 424, 646, "ETAPA 3: CENTRAL & COLA OFFLINE", accent=(235, 175, 70))
    central = queue.get("central") if isinstance(queue.get("central"), Mapping) else {}
    qs = queue.get("queue_summary") if isinstance(queue.get("queue_summary"), Mapping) else {}
    c_ok = bool(central.get("reachable"))
    c_col = (85, 225, 130) if c_ok else (85, 105, 245)
    c_txt = "Central: CONECTADA" if c_ok else f"Central: SIN CONEXION ({central.get('last_error') or 'sin check'})"
    cv2.putText(canvas, c_txt[:46], (24, 426), font, 0.47, c_col, 1)
    cv2.putText(canvas, f"URL: {central.get('url', '-')}"[:48], (24, 450), font, 0.42, (185, 195, 210), 1)
    cv2.putText(
        canvas,
        f"pending={qs.get('pending_create', 0)}  synced={qs.get('synced_event', 0)}  "
        f"fail={qs.get('failed', 0)}  ok={qs.get('completed', 0)}",
        (24, 474),
        font,
        0.43,
        (230, 235, 245),
        1,
    )
    cv2.putText(
        canvas,
        f"Frames pend: {qs.get('pending_frames', 0)}   Spool: {qs.get('spool_size_mb', 0)}/{qs.get('max_spool_size_mb', 0)} MB",
        (24, 496),
        font,
        0.43,
        (170, 210, 240),
        1,
    )
    q_events = queue.get("events") or []
    ey = 524
    if not q_events:
        cv2.putText(canvas, "Cola vacia (sin eventos pendientes)", (24, ey), font, 0.43, (150, 160, 175), 1)
    else:
        for idx_q, qev in enumerate(q_events[:5]):
            if not isinstance(qev, Mapping):
                continue
            prefix = ">" if idx_q == (event_idx % max(1, len(q_events))) else " "
            line = (
                f"{prefix}{str(qev.get('client_event_uuid', ''))[:14]} cam_{qev.get('camera_channel')} "
                f"{qev.get('status')} ({qev.get('frames_pending', 0)}f)"
            )
            col_q = (245, 230, 120) if prefix == ">" else (200, 208, 222)
            cv2.putText(canvas, line[:48], (20, ey), font, 0.41, col_q, 1)
            ey += 22

    # Bottom control strip
    cv2.rectangle(canvas, (14, 654), (424, 706), (24, 29, 40), -1)
    cv2.rectangle(canvas, (14, 654), (424, 706), (52, 62, 82), 1)
    cv2.putText(canvas, "[R] Refrescar  [N/P] Snapshot  [Q] Salir", (24, 676), font, 0.43, (220, 228, 240), 1)
    if status_msg:
        cv2.putText(canvas, status_msg[:48], (24, 697), font, 0.41, (105, 215, 245), 1)

    # Center Column: Etapa 2 Walk-Test Activity
    _draw_panel_box(canvas, 434, 66, 906, 706, "ETAPA 2: ACTIVIDAD EN VIVO (WALK-TEST)", accent=(80, 225, 145))
    items = list(activity.get("items") or [])
    if not items:
        cv2.putText(canvas, "Esperando eventos del pipeline...", (452, 130), font, 0.52, (165, 175, 195), 1)
        cv2.putText(canvas, "Camina delante de una camara configurada", (452, 160), font, 0.46, (140, 150, 170), 1)
        cv2.putText(canvas, "para validar movimiento -> YOLO -> cola central.", (452, 186), font, 0.46, (140, 150, 170), 1)
    else:
        ay = 118
        for item in reversed(items[-24:]):
            if not isinstance(item, Mapping):
                continue
            ts = _short_hhmmss(item.get("timestamp"))
            summary = str(item.get("summary") or "")
            col = _activity_color(str(item.get("type") or ""), summary)
            cv2.putText(canvas, f"[{ts}] {summary}"[:54], (446, ay), font, 0.44, col, 1)
            ay += 24
            if ay > 692:
                break

    # Right Column: Evidencia / Snapshot remoto
    _draw_panel_box(canvas, 916, 66, 1266, 706, "EVIDENCIA REMOTA (SNAPSHOT)", accent=(165, 140, 245))
    snap = report.get("snapshot_image")
    box_x, box_y, box_w, box_h = 928, 108, 326, 260
    if isinstance(snap, np.ndarray) and snap.size > 0:
        fitted = _fit_image_into_box(snap, box_w, box_h)
        canvas[box_y : box_y + box_h, box_x : box_x + box_w] = fitted
    else:
        cv2.rectangle(canvas, (box_x, box_y), (box_x + box_w, box_y + box_h), (16, 20, 28), -1)
        cv2.rectangle(canvas, (box_x, box_y), (box_x + box_w, box_y + box_h), (58, 68, 88), 1)
        cv2.putText(canvas, "Sin snapshot disponible aun", (box_x + 42, box_y + 124), font, 0.48, (165, 175, 195), 1)

    snap_uuid = report.get("snapshot_event_uuid") or "-"
    cv2.putText(canvas, f"Evento: {str(snap_uuid)[:34]}", (928, 398), font, 0.45, (235, 240, 250), 1)
    sel_ev: Optional[Mapping[str, Any]] = None
    for qev in q_events:
        if isinstance(qev, Mapping) and str(qev.get("client_event_uuid")) == str(snap_uuid):
            sel_ev = qev
            break
    if sel_ev is None and q_events and isinstance(q_events[0], Mapping):
        sel_ev = q_events[event_idx % len(q_events)]

    if sel_ev is not None:
        meta_lines = [
            f"Canal: cam_{sel_ev.get('camera_channel', '-')}",
            f"Confianza: {round(_safe_float(sel_ev.get('confidence'), 0.0) * 100)}%",
            f"Estado cola: {sel_ev.get('status', '-')}",
            f"Frames pendientes: {sel_ev.get('frames_pending', 0)} / {sel_ev.get('frames_total', 0)}",
            f"Detectado: {str(sel_ev.get('detected_at', '-'))[:22]}",
            f"Error central: {str(sel_ev.get('last_error') or 'ninguno')[:30]}",
        ]
        my = 430
        for ml in meta_lines:
            cv2.putText(canvas, ml, (928, my), font, 0.44, (195, 208, 225), 1)
            my += 26

    return canvas


def run_diagnostic_once(
    base_url: str,
    token: Optional[str] = None,
    output_path: Path = DEFAULT_OUTPUT_PATH,
) -> Tuple[Dict[str, Any], Path]:
    """Ejecuta un diagnostico completo de 3 etapas y guarda captura PNG/JPG."""
    report = run_field_diagnostic_report(base_url=base_url, token=token)
    canvas = render_field_diagnostic_frame(
        report=report,
        base_url=base_url,
        status_msg="Diagnostico --once completado",
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(output_path), canvas)
    return report, output_path


def run_preview_once(
    db_path: Path = DEFAULT_DB_PATH,
    suggestions_dir: Path = DEFAULT_SUGGESTIONS_DIR,
    output_path: Path = DEFAULT_OUTPUT_PATH,
) -> Path:
    events = load_suggested_events(db_path=db_path, suggestions_dir=suggestions_dir)
    canvas = render_suggestion_dashboard_frame(events, status_msg="Snapshot --once generado")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(output_path), canvas)
    return output_path


def _run_cli_diagnostics(
    base_url: str,
    token: str,
    interval: float,
    once: bool,
) -> None:
    report = run_field_diagnostic_report(base_url=base_url, token=token or None)
    print(format_diagnostic_report_text(report, base_url=base_url))
    if once:
        if not report["reachable"]:
            sys.exit(1)
        return

    print("")
    print(f"[walk-test] Escuchando actividad en vivo cada {max(0.5, interval):.1f}s (Ctrl+C para salir)...")
    last_seq_id = int(report.get("activity", {}).get("latest_seq_id") or 0)
    last_queue_sig = (
        report.get("queue", {}).get("central", {}).get("reachable"),
        report.get("queue", {}).get("central", {}).get("last_status_code"),
        report.get("queue", {}).get("queue_summary", {}).get("pending_create"),
        report.get("queue", {}).get("queue_summary", {}).get("synced_event"),
    )
    poll_count = 0
    try:
        while True:
            time.sleep(max(0.5, interval))
            poll_count += 1
            a_code, act_data, a_err = fetch_edge_activity(
                base_url,
                token=token or None,
                since_id=last_seq_id,
                limit=50,
            )
            if a_code == 200 and act_data:
                latest_remote = int(act_data.get("latest_seq_id") or 0)
                if latest_remote < last_seq_id:
                    print("[aviso] Reinicio detectado en edge_client; resincronizando actividad...")
                    _, reset_data, _ = fetch_edge_activity(
                        base_url,
                        token=token or None,
                        since_id=0,
                        limit=50,
                    )
                    if reset_data:
                        act_data = reset_data
                        latest_remote = int(act_data.get("latest_seq_id") or 0)
                    last_seq_id = 0
                for item in act_data.get("items") or []:
                    ts = _short_hhmmss(item.get("timestamp"))
                    print(f"[{ts}] #{item.get('seq_id')} {item.get('summary')}")
                last_seq_id = max(last_seq_id, latest_remote)
            elif a_err:
                print(f"[aviso] Error consultando actividad: {a_err}")

            if poll_count % 5 == 0:
                q_code, q_data, _ = fetch_edge_queue(base_url, token=token or None, limit=10)
                if q_code == 200 and q_data:
                    qs = q_data.get("queue_summary") or {}
                    c = q_data.get("central") or {}
                    sig = (
                        c.get("reachable"),
                        c.get("last_status_code"),
                        qs.get("pending_create"),
                        qs.get("synced_event"),
                    )
                    if sig != last_queue_sig:
                        last_queue_sig = sig
                        print(
                            f"[cola] central_ok={c.get('reachable')} http={c.get('last_status_code')} "
                            f"pending={qs.get('pending_create', 0)} synced={qs.get('synced_event', 0)} "
                            f"frames_pend={qs.get('pending_frames', 0)}"
                        )
    except KeyboardInterrupt:
        print("\n[walk-test] Diagnostico finalizado.")


def _run_remote_gui_diagnostics(
    base_url: str,
    token: str,
    interval: float,
) -> None:
    poll_every = max(0.5, interval)
    selected_uuid: Optional[str] = None
    event_idx = 0
    report = run_field_diagnostic_report(base_url=base_url, token=token or None)
    last_refresh = time.monotonic()
    status_msg = "En vivo"

    try:
        while True:
            now = time.monotonic()
            if now - last_refresh >= poll_every:
                report = run_field_diagnostic_report(
                    base_url=base_url,
                    token=token or None,
                    selected_event_uuid=selected_uuid,
                )
                last_refresh = now

            canvas = render_field_diagnostic_frame(
                report=report,
                base_url=base_url,
                event_idx=event_idx,
                status_msg=status_msg,
            )
            cv2.imshow("REC-CAM | Diagnostico de Campo (HTTP)", canvas)
            key = cv2.waitKey(60) & 0xFF
            q_events = report.get("queue", {}).get("events") or []

            if key in (ord("q"), 27):
                break
            elif key == ord("r"):
                report = run_field_diagnostic_report(
                    base_url=base_url,
                    token=token or None,
                    selected_event_uuid=selected_uuid,
                )
                last_refresh = time.monotonic()
                status_msg = "Refrescado manualmente"
            elif key == ord("n") and q_events:
                event_idx = (event_idx + 1) % len(q_events)
                selected_uuid = str(q_events[event_idx].get("client_event_uuid") or "") or None
                report = run_field_diagnostic_report(
                    base_url=base_url,
                    token=token or None,
                    selected_event_uuid=selected_uuid,
                )
                last_refresh = time.monotonic()
                status_msg = f"Evento {event_idx + 1}/{len(q_events)}"
            elif key == ord("p") and q_events:
                event_idx = (event_idx - 1) % len(q_events)
                selected_uuid = str(q_events[event_idx].get("client_event_uuid") or "") or None
                report = run_field_diagnostic_report(
                    base_url=base_url,
                    token=token or None,
                    selected_event_uuid=selected_uuid,
                )
                last_refresh = time.monotonic()
                status_msg = f"Evento {event_idx + 1}/{len(q_events)}"
    finally:
        cv2.destroyAllWindows()


def _run_local_preview_gui(args: argparse.Namespace) -> None:
    events = load_suggested_events(db_path=args.db, suggestions_dir=args.suggestions_dir)
    event_idx = 0
    frame_idx = 0
    playing = True
    live_mode = bool(args.live and not args.live_cams)
    multicam_mode = bool(args.live_cams)
    cap: Optional[cv2.VideoCapture] = None
    multicam_mgr: Optional[_MultiCamManager] = None
    bg_sub = cv2.createBackgroundSubtractorMOG2(history=300, varThreshold=25, detectShadows=True)
    last_reload = time.monotonic()
    last_frame_step = time.monotonic()
    status_msg = "Mosaico Dahua activo" if multicam_mode else "Modo local"

    if multicam_mode:
        multicam_mgr = _MultiCamManager(env_path=args.env)
        multicam_mgr.start()

    try:
        while True:
            now = time.monotonic()
            if now - last_reload >= 2.0:
                events = load_suggested_events(db_path=args.db, suggestions_dir=args.suggestions_dir)
                last_reload = now

            if playing and events and (now - last_frame_step) >= 0.7:
                frame_idx += 1
                last_frame_step = now

            live_frame: Optional[np.ndarray] = None
            multicam_panel: Optional[np.ndarray] = None

            if multicam_mode:
                if multicam_mgr is None:
                    multicam_mgr = _MultiCamManager(env_path=args.env)
                    multicam_mgr.start()
                multicam_panel = multicam_mgr.render_panel(events=events)
            elif live_mode:
                if cap is None:
                    cap = cv2.VideoCapture(args.webcam_index)
                if cap is not None and cap.isOpened():
                    ok, frame = cap.read()
                    if ok and frame is not None:
                        mask = bg_sub.apply(frame)
                        _, mask = cv2.threshold(mask, 200, 255, cv2.THRESH_BINARY)
                        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                        for c in contours:
                            if cv2.contourArea(c) >= 1500:
                                x, y, w, h = cv2.boundingRect(c)
                                cv2.rectangle(frame, (x, y), (x + w, y + h), (0, 255, 0), 2)
                        live_frame = frame
                else:
                    status_msg = "No se pudo abrir la webcam local"

            canvas = render_suggestion_dashboard_frame(
                events=events,
                event_idx=event_idx,
                frame_idx=frame_idx,
                live_frame=live_frame,
                status_msg=status_msg,
                multicam_panel=multicam_panel,
            )
            cv2.imshow("REC-CAM | Edge Suggestions Preview (Local)", canvas)
            key = cv2.waitKey(30) & 0xFF

            if key in (ord("q"), 27):
                break
            elif key == ord("n") and events:
                event_idx = (event_idx + 1) % len(events)
                frame_idx = 0
            elif key == ord("p") and events:
                event_idx = (event_idx - 1) % len(events)
                frame_idx = 0
            elif key == ord(" "):
                playing = not playing
                status_msg = "Reproduciendo rafaga" if playing else "Pausado"
            elif key == ord("r"):
                events = load_suggested_events(db_path=args.db, suggestions_dir=args.suggestions_dir)
                status_msg = f"Recargado ({len(events)} eventos)"
            elif key == ord("m"):
                multicam_mode = not multicam_mode
                if multicam_mode:
                    live_mode = False
                    if cap is not None:
                        cap.release()
                        cap = None
                    if multicam_mgr is None:
                        multicam_mgr = _MultiCamManager(env_path=args.env)
                    multicam_mgr.start()
                    status_msg = f"Mosaico {len(multicam_mgr.channels)} cams activo"
                else:
                    if multicam_mgr is not None:
                        multicam_mgr.stop()
                    status_msg = "Vista de sugerencias"
            elif key == ord("w"):
                live_mode = not live_mode
                if live_mode and multicam_mode:
                    multicam_mode = False
                    if multicam_mgr is not None:
                        multicam_mgr.stop()
                if not live_mode and cap is not None:
                    cap.release()
                    cap = None
                status_msg = "Webcam activa" if live_mode else "Vista de sugerencias"
            elif key == ord("d"):
                created_id = create_demo_suggestion_event(args.suggestions_dir, live_frame=live_frame)
                events = load_suggested_events(db_path=args.db, suggestions_dir=args.suggestions_dir)
                event_idx = 0
                frame_idx = 0
                live_mode = False
                multicam_mode = False
                if multicam_mgr is not None:
                    multicam_mgr.stop()
                status_msg = f"Sugerencia creada: {created_id}"
    finally:
        if multicam_mgr is not None:
            multicam_mgr.stop()
        if cap is not None:
            cap.release()
        cv2.destroyAllWindows()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Cliente de diagnostico remoto (HTTP) y visor OpenCV para edge_client"
    )
    parser.add_argument("--host", type=str, default="localhost", help="IP o hostname del Raspberry Pi / edge_client")
    parser.add_argument("--port", type=int, default=8001, help="Puerto HTTP de diagnostico de edge_client (default 8001)")
    parser.add_argument("--url", type=str, default=None, help="URL base completa (anula --host/--port)")
    parser.add_argument(
        "--token",
        type=str,
        default=os.environ.get("DIAGNOSTICS_TOKEN", ""),
        help="Token opcional X-Diagnostics-Token para /api/diagnostics/*",
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="Ejecutar en modo terminal sin abrir ventana OpenCV (ideal por SSH o campo)",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=1.5,
        help="Intervalo de refresco en segundos para el diagnostico HTTP en vivo",
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help="Usar modo legado leyendo SQLite/sugerencias directamente del disco local",
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Ruta a edge_buffer.db (--local)")
    parser.add_argument(
        "--suggestions-dir",
        type=Path,
        default=DEFAULT_SUGGESTIONS_DIR,
        help="Directorio de sugerencias locales (--local)",
    )
    parser.add_argument("--env", type=Path, default=DEFAULT_ENV_PATH, help="Ruta al archivo .env de edge_client")
    parser.add_argument("--live", action="store_true", help="Iniciar mostrando Webcam en vivo (MOG2 local)")
    parser.add_argument(
        "--live-cams",
        action="store_true",
        help="Iniciar mostrando el mosaico RTSP en vivo de los canales en RTSP_CAMS (subtype=1)",
    )
    parser.add_argument(
        "--check-cams",
        action="store_true",
        help="Verificar conectividad RTSP/HTTP CGI de todas las cámaras configuradas en RTSP_CAMS",
    )
    parser.add_argument("--webcam-index", type=int, default=0, help="Índice de webcam local")
    parser.add_argument("--once", action="store_true", help="Generar snapshot/reporte unico sin bucle interactivo")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH, help="Ruta salida para --once")
    parser.add_argument(
        "--multicam-output",
        type=Path,
        default=DEFAULT_MULTICAM_OUTPUT_PATH,
        help="Ruta salida para el mosaico generado por --check-cams",
    )
    args = parser.parse_args()

    if args.check_cams:
        results = check_configured_cameras(env_path=args.env, output_path=args.multicam_output)
        online_count = sum(1 for r in results if r["online"])
        for res in results:
            state = f"ONLINE ({res['source_mode']} {res['resolution']})" if res["online"] else "OFFLINE"
            print(f"[check-cams] Canal #{res['channel']}: {state} -> {res['masked_url']}")
        print(f"[check-cams] Resumen: {online_count}/{len(results)} canales en linea | Captura: {args.multicam_output}")
        return

    if args.local or args.live or args.live_cams:
        if args.once:
            out = run_preview_once(
                db_path=args.db,
                suggestions_dir=args.suggestions_dir,
                output_path=args.output,
            )
            print(f"[preview] Imagen generada en: {out}")
            return
        _run_local_preview_gui(args)
        return

    base_url = build_edge_base_url(host=args.host, port=args.port, url=args.url)
    token = (args.token or "").strip()

    if args.cli:
        _run_cli_diagnostics(
            base_url=base_url,
            token=token,
            interval=args.interval,
            once=args.once,
        )
        return

    if args.once:
        report, out = run_diagnostic_once(
            base_url=base_url,
            token=token or None,
            output_path=args.output,
        )
        print(format_diagnostic_report_text(report, base_url=base_url))
        print(f"[diagnostico] Imagen generada en: {out}")
        if not report["reachable"]:
            sys.exit(1)
        return

    _run_remote_gui_diagnostics(
        base_url=base_url,
        token=token,
        interval=args.interval,
    )


if __name__ == "__main__":
    main()

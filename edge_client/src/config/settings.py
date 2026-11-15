from __future__ import annotations

import os
import platform
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional
from urllib.parse import quote

import cv2
import numpy as np
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parents[2]
load_dotenv(BASE_DIR / ".env")

DEFAULT_TARGET_CLASSES = "person"
MAX_BURST_FRAMES_LIMIT = 120

# Áreas de referencia heredadas (compatibilidad con scripts de tracking previos)
AREA_CAM6_A = np.array([
    [56, 264],
    [76, 11],
    [302, 42],
    [290, 311],
])
AREA_CAM6_B = np.array([
    [295, 313],
    [304, 35],
    [621, 141],
    [618, 378],
])

FONT = cv2.FONT_HERSHEY_SIMPLEX
FONT_SCALE = 1
THICKNESS = 2
FRAME_RESIZE = (640, 640)

IS_MAC = platform.system() == "Darwin"
IS_RASPBERRYPI = False
try:
    with open("/sys/firmware/devicetree/base/model", "r", encoding="utf-8") as _f:
        if "Raspberry Pi" in _f.read():
            IS_RASPBERRYPI = True
except OSError:
    pass


def _strip_inline_comment(value: Optional[str]) -> str:
    if value is None:
        return ""
    cleaned = str(value).strip()
    if " #" in cleaned:
        cleaned = cleaned.split(" #", 1)[0].strip()
    elif "\t#" in cleaned:
        cleaned = cleaned.split("\t#", 1)[0].strip()
    return cleaned


def _get_env_str(env: Mapping[str, str], key: str, default: str = "", strip_comment: bool = True) -> str:
    raw = env.get(key)
    if raw is None:
        return default
    return _strip_inline_comment(raw) if strip_comment else str(raw).strip()


def _get_env_int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = _get_env_str(env, key, "")
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _get_env_float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = _get_env_str(env, key, "")
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _get_env_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = _get_env_str(env, key, "")
    if not raw:
        return default
    return raw.lower() in {"1", "true", "yes", "on"}


def _clamp_port(value: int, default: int) -> int:
    return value if 1 <= value <= 65535 else default


def _parse_cams(env: Mapping[str, str], default_cam: int) -> list[int]:
    raw_cams = _get_env_str(env, "RTSP_CAMS", "")
    if raw_cams:
        cams = [int(c.strip()) for c in raw_cams.split(",") if c.strip().isdigit() and int(c.strip()) >= 1]
        if cams:
            return cams
    return [max(1, default_cam)]


@dataclass(frozen=True)
class EdgeSettings:
    rtsp_hostname: str
    rtsp_port: int
    rtsp_http_port: int
    rtsp_user: str
    rtsp_pass: str = field(repr=False)
    rtsp_type_video: int
    rtsp_subtype_substream: int
    rtsp_subtype_mainstream: int
    rtsp_cam: int
    rtsp_cams: list[int]
    webcam_mode: bool
    webcam_index: int
    skip_frames: int
    conf_threshold: float
    model_name: str
    app_env: str
    show_video: bool
    target_classes: set[str]
    area_minima: int
    debounce_seconds: float
    yolo_burst_frames: int
    imgsz: int
    central_api_url: str
    edge_device_id: str
    edge_api_key: str = field(repr=False)
    burst_duration_seconds: int
    burst_fps: int
    heartbeat_interval_seconds: int
    max_spool_size_mb: float
    enable_dahua_events: bool
    save_local_suggestions: bool
    suggestions_dir: Path = field(default_factory=lambda: BASE_DIR / "data" / "suggestions")
    diagnostics_enabled: bool = True
    diagnostics_token: str = field(default="", repr=False)
    burst_max_duration_seconds: int = 60
    burst_empty_streak_to_close: int = 3
    burst_pre_roll_seconds: int = 3
    camera_cooldown_seconds: float = 6.0
    camera_max_cap_cooldown_seconds: float = 20.0


def build_device_auth_headers(device_id: str, api_key: str) -> dict[str, str]:
    """Construye cabeceras autenticadas salientes hacia central_server."""
    return {
        "X-Device-Id": str(device_id),
        "X-Api-Key": str(api_key),
    }


def build_dahua_http_base(hostname: str, http_port: int = 80) -> str:
    """Construye el origen HTTP base para endpoints CGI de un grabador Dahua."""
    resolved_port = _clamp_port(int(http_port), 80)
    host_part = hostname if (resolved_port == 80 or ":" in hostname) else f"{hostname}:{resolved_port}"
    return f"http://{host_part}"


def validate_config(env: Optional[Mapping[str, str]] = None) -> bool:
    """Retorna True solo si las credenciales y host RTSP Dahua están completos."""
    source_env = os.environ if env is None else env
    hostname = _get_env_str(source_env, "RTSP_HOSTNAME", "")
    user = _get_env_str(source_env, "RTSP_USER", "")
    password = _get_env_str(source_env, "RTSP_PASS", "", strip_comment=False)
    return bool(hostname and user and password)


def is_webcam_mode(env: Optional[Mapping[str, str]] = None) -> bool:
    """Asume modo webcam cuando USE_WEBCAM=true o faltan variables RTSP."""
    source_env = os.environ if env is None else env
    if _get_env_bool(source_env, "USE_WEBCAM", False):
        return True
    return not validate_config(source_env)


def build_rtsp_url(
    channel: Optional[int] = None,
    subtype: Optional[int] = None,
    env: Optional[Mapping[str, str]] = None,
) -> str | int:
    """Construye la URL RTSP Dahua o devuelve el índice de webcam si no hay config RTSP."""
    source_env = os.environ if env is None else env
    if is_webcam_mode(source_env):
        return max(0, _get_env_int(source_env, "WEBCAM_INDEX", 0))

    hostname = _get_env_str(source_env, "RTSP_HOSTNAME", "")
    port = _clamp_port(_get_env_int(source_env, "RTSP_PORT", 554), 554)
    user = quote(_get_env_str(source_env, "RTSP_USER", ""), safe="")
    password = quote(_get_env_str(source_env, "RTSP_PASS", "", strip_comment=False), safe="")
    cam = max(1, int(channel) if channel is not None else _get_env_int(source_env, "RTSP_CAM", 1))
    resolved_subtype = (
        int(subtype)
        if subtype is not None
        else _get_env_int(
            source_env,
            "RTSP_SUBTYPE_SUBSTREAM",
            _get_env_int(source_env, "RTSP_TYPE_VIDEO", 1),
        )
    )
    host_part = hostname if (port == 554 or ":" in hostname) else f"{hostname}:{port}"
    return f"rtsp://{user}:{password}@{host_part}/cam/realmonitor?channel={cam}&subtype={resolved_subtype}"


def build_snapshot_url(
    channel: int = 1,
    subtype: int = 0,
    env: Optional[Mapping[str, str]] = None,
) -> Optional[str]:
    """Construye la URL CGI de snapshot HD Dahua, o None en modo webcam."""
    source_env = os.environ if env is None else env
    if is_webcam_mode(source_env):
        return None
    hostname = _get_env_str(source_env, "RTSP_HOSTNAME", "")
    http_port = _clamp_port(_get_env_int(source_env, "RTSP_HTTP_PORT", 80), 80)
    base = build_dahua_http_base(hostname, http_port)
    return f"{base}/cgi-bin/snapshot.cgi?channel={max(1, int(channel))}&subtype={int(subtype)}"


def mask_rtsp_url(source: str | int) -> str:
    """Enmascara credenciales en URLs RTSP/HTTP antes de registrarlas en logs."""
    if isinstance(source, int):
        return f"webcam:{source}"
    return re.sub(r"(rtsp|https?)://([^:/@]+):([^@]+)@", r"\1://\2:***@", str(source))


def load_settings(env: Optional[Mapping[str, str]] = None) -> EdgeSettings:
    source_env = os.environ if env is None else env
    rtsp_cam = max(1, _get_env_int(source_env, "RTSP_CAM", 1))
    rtsp_cams = _parse_cams(source_env, rtsp_cam)
    app_env = _get_env_str(source_env, "APP_ENV", "production")
    is_dev_env = app_env in {"development", "local"}
    show_video = _get_env_bool(source_env, "SHOW_VIDEO", is_dev_env)

    raw_targets = _get_env_str(source_env, "TARGET_CLASSES", DEFAULT_TARGET_CLASSES)
    target_classes = {cls.strip().lower() for cls in raw_targets.split(",") if cls.strip()}
    if not target_classes:
        target_classes = {"person"}

    model_name = _get_env_str(source_env, "MODEL_NAME", "") or "yolo11n.pt"
    conf_raw = _get_env_float(source_env, "CONF_THRESHOLD", 0.48)
    conf_threshold = max(0.01, min(1.0, conf_raw))

    webcam_mode = is_webcam_mode(source_env)
    enable_dahua_events = _get_env_bool(source_env, "ENABLE_DAHUA_EVENTS", not webcam_mode)
    save_local_suggestions = _get_env_bool(source_env, "SAVE_LOCAL_SUGGESTIONS", is_dev_env)
    suggestions_raw = _get_env_str(source_env, "EDGE_SUGGESTIONS_DIR", "")
    suggestions_dir = Path(suggestions_raw) if suggestions_raw else (BASE_DIR / "data" / "suggestions")

    burst_duration_seconds = max(1, _get_env_int(source_env, "BURST_DURATION_SECONDS", 15))
    raw_max_dur_str = _get_env_str(source_env, "BURST_MAX_DURATION_SECONDS", "")
    if raw_max_dur_str:
        burst_max_duration_seconds = max(
            burst_duration_seconds,
            _get_env_int(source_env, "BURST_MAX_DURATION_SECONDS", max(burst_duration_seconds, 60)),
        )
    else:
        burst_max_duration_seconds = (
            max(burst_duration_seconds, 60)
            if burst_duration_seconds >= 15
            else burst_duration_seconds
        )
    burst_pre_roll_seconds = max(0, min(10, _get_env_int(source_env, "BURST_PRE_ROLL_SECONDS", 3)))

    return EdgeSettings(
        rtsp_hostname=_get_env_str(source_env, "RTSP_HOSTNAME", ""),
        rtsp_port=_clamp_port(_get_env_int(source_env, "RTSP_PORT", 554), 554),
        rtsp_http_port=_clamp_port(_get_env_int(source_env, "RTSP_HTTP_PORT", 80), 80),
        rtsp_user=_get_env_str(source_env, "RTSP_USER", ""),
        rtsp_pass=_get_env_str(source_env, "RTSP_PASS", "", strip_comment=False),
        rtsp_type_video=_get_env_int(source_env, "RTSP_TYPE_VIDEO", 1),
        rtsp_subtype_substream=_get_env_int(source_env, "RTSP_SUBTYPE_SUBSTREAM", 1),
        rtsp_subtype_mainstream=_get_env_int(source_env, "RTSP_SUBTYPE_MAINSTREAM", 0),
        rtsp_cam=rtsp_cam,
        rtsp_cams=rtsp_cams,
        webcam_mode=webcam_mode,
        webcam_index=max(0, _get_env_int(source_env, "WEBCAM_INDEX", 0)),
        skip_frames=max(0, _get_env_int(source_env, "SKIP_FRAMES", 0)),
        conf_threshold=conf_threshold,
        model_name=model_name,
        app_env=app_env,
        show_video=show_video,
        target_classes=target_classes,
        area_minima=max(1, _get_env_int(source_env, "MOTION_MIN_AREA", 1500)),
        debounce_seconds=max(0.0, _get_env_float(source_env, "DEBOUNCE_SECONDS", 4.0)),
        yolo_burst_frames=max(1, _get_env_int(source_env, "YOLO_BURST_FRAMES", 6)),
        imgsz=max(160, _get_env_int(source_env, "YOLO_IMGSZ", 320 if IS_RASPBERRYPI else 640)),
        central_api_url=_get_env_str(source_env, "CENTRAL_API_URL", "http://localhost:8000").rstrip("/"),
        edge_device_id=_get_env_str(source_env, "EDGE_DEVICE_ID", "rpi5-cliente-001"),
        edge_api_key=_get_env_str(source_env, "EDGE_API_KEY", ""),
        burst_duration_seconds=burst_duration_seconds,
        burst_fps=max(1, _get_env_int(source_env, "BURST_FPS", 1)),
        heartbeat_interval_seconds=max(5, _get_env_int(source_env, "HEARTBEAT_INTERVAL_SECONDS", 60)),
        max_spool_size_mb=max(0.001, _get_env_float(source_env, "MAX_SPOOL_SIZE_MB", 256.0)),
        enable_dahua_events=enable_dahua_events,
        save_local_suggestions=save_local_suggestions,
        suggestions_dir=suggestions_dir,
        diagnostics_enabled=_get_env_bool(source_env, "DIAGNOSTICS_ENABLED", True),
        diagnostics_token=_get_env_str(source_env, "DIAGNOSTICS_TOKEN", "", strip_comment=False),
        burst_max_duration_seconds=burst_max_duration_seconds,
        burst_empty_streak_to_close=max(1, _get_env_int(source_env, "BURST_EMPTY_STREAK_TO_CLOSE", 3)),
        burst_pre_roll_seconds=burst_pre_roll_seconds,
        camera_cooldown_seconds=max(0.0, _get_env_float(source_env, "CAMERA_COOLDOWN_SECONDS", 6.0)),
        camera_max_cap_cooldown_seconds=max(
            0.0, _get_env_float(source_env, "CAMERA_MAX_CAP_COOLDOWN_SECONDS", 20.0)
        ),
    )


# Constantes a nivel de módulo para compatibilidad con scripts existentes
_DEFAULT_SETTINGS = load_settings()
HOSTNAME: Optional[str] = _DEFAULT_SETTINGS.rtsp_hostname or None
TYPE_VIDEO: Optional[str] = os.getenv("RTSP_TYPE_VIDEO") or (
    str(_DEFAULT_SETTINGS.rtsp_type_video) if validate_config() else None
)
RTSP_USER: Optional[str] = _DEFAULT_SETTINGS.rtsp_user or None
RTSP_PASS: Optional[str] = _DEFAULT_SETTINGS.rtsp_pass or None
RTSP_CAM: int = _DEFAULT_SETTINGS.rtsp_cam
RTSP_CAMS: list[int] = _DEFAULT_SETTINGS.rtsp_cams
SKIP_FRAMES: int = _DEFAULT_SETTINGS.skip_frames
CONF_THRESHOLD: float = _DEFAULT_SETTINGS.conf_threshold
MODEL_NAME: str = _DEFAULT_SETTINGS.model_name
APP_ENV: str = _DEFAULT_SETTINGS.app_env
SHOW_VIDEO: bool = _DEFAULT_SETTINGS.show_video
TARGET_CLASSES: set[str] = _DEFAULT_SETTINGS.target_classes

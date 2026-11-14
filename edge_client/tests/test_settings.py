from __future__ import annotations

from pathlib import Path

from src.config.settings import (
    build_rtsp_url,
    build_snapshot_url,
    is_webcam_mode,
    load_settings,
    mask_rtsp_url,
    validate_config,
)


def test_fallback_to_webcam_when_rtsp_env_missing():
    env: dict[str, str] = {}

    assert validate_config(env) is False
    assert is_webcam_mode(env) is True
    assert build_rtsp_url(channel=1, subtype=1, env=env) == 0

    settings = load_settings(env)
    assert settings.webcam_mode is True
    assert settings.webcam_index == 0
    assert settings.rtsp_cams == [1]
    assert settings.burst_duration_seconds == 15
    assert settings.burst_fps == 1
    assert settings.area_minima == 1500
    assert settings.debounce_seconds == 4.0


def test_fallback_to_webcam_respects_custom_webcam_index():
    env = {
        "RTSP_HOSTNAME": "",
        "RTSP_USER": "   ",
        "RTSP_PASS": "",
        "WEBCAM_INDEX": "2",
    }

    assert validate_config(env) is False
    assert is_webcam_mode(env) is True
    assert build_rtsp_url(channel=3, subtype=0, env=env) == 2
    assert build_snapshot_url(channel=3, subtype=0, env=env) is None


def test_dahua_rtsp_urls_and_inline_comment_sanitization():
    env = {
        "RTSP_HOSTNAME": "192.168.1.2 #:554",
        "RTSP_PORT": "554",
        "RTSP_USER": "admin",
        "RTSP_PASS": "secret_pass",
        "RTSP_TYPE_VIDEO": "1",
        "RTSP_SUBTYPE_SUBSTREAM": "1",
        "RTSP_SUBTYPE_MAINSTREAM": "0",
        "RTSP_CAMS": "1, 4, 6, 7",
        "CONF_THRESHOLD": "0.52",
        "TARGET_CLASSES": "person",
    }

    assert validate_config(env) is True
    assert is_webcam_mode(env) is False

    sub_url = build_rtsp_url(channel=6, subtype=1, env=env)
    main_url = build_rtsp_url(channel=6, subtype=0, env=env)
    snap_url = build_snapshot_url(channel=6, subtype=0, env=env)

    assert sub_url == "rtsp://admin:secret_pass@192.168.1.2/cam/realmonitor?channel=6&subtype=1"
    assert main_url == "rtsp://admin:secret_pass@192.168.1.2/cam/realmonitor?channel=6&subtype=0"
    assert snap_url == "http://192.168.1.2/cgi-bin/snapshot.cgi?channel=6&subtype=0"
    assert mask_rtsp_url(sub_url) == "rtsp://admin:***@192.168.1.2/cam/realmonitor?channel=6&subtype=1"

    settings = load_settings(env)
    assert settings.rtsp_hostname == "192.168.1.2"
    assert settings.rtsp_cams == [1, 4, 6, 7]
    assert settings.conf_threshold == 0.52
    assert settings.target_classes == {"person"}


def test_custom_rtsp_port_and_device_defaults():
    env = {
        "RTSP_HOSTNAME": "10.0.0.50",
        "RTSP_PORT": "8554",
        "RTSP_USER": "operator",
        "RTSP_PASS": "pass123",
    }

    assert validate_config(env) is True
    assert (
        build_rtsp_url(channel=2, subtype=1, env=env)
        == "rtsp://operator:pass123@10.0.0.50:8554/cam/realmonitor?channel=2&subtype=1"
    )


def test_settings_repr_hides_secrets():
    settings = load_settings(
        {
            "RTSP_HOSTNAME": "10.0.0.50",
            "RTSP_USER": "operator",
            "RTSP_PASS": "ultra_secret_rtsp_pwd",
            "EDGE_API_KEY": "ultra_secret_api_key",
        }
    )
    rendered = repr(settings)
    assert "ultra_secret_rtsp_pwd" not in rendered
    assert "ultra_secret_api_key" not in rendered

    assert load_settings({"APP_ENV": "production"}).save_local_suggestions is False
    assert load_settings({"APP_ENV": "development"}).save_local_suggestions is True


def test_env_example_contains_ideal_dahua_configuration():
    env_example = Path(__file__).resolve().parents[1] / ".env.example"
    assert env_example.is_file()
    content = env_example.read_text(encoding="utf-8")

    required_keys = [
        "RTSP_HOSTNAME=",
        "RTSP_PORT=",
        "RTSP_USER=",
        "RTSP_PASS=",
        "RTSP_TYPE_VIDEO=1",
        "RTSP_SUBTYPE_SUBSTREAM=1",
        "RTSP_SUBTYPE_MAINSTREAM=0",
        "RTSP_CAM=",
        "RTSP_CAMS=",
        "WEBCAM_INDEX=",
        "CENTRAL_API_URL=",
        "EDGE_DEVICE_ID=",
        "EDGE_API_KEY=",
        "BURST_DURATION_SECONDS=15",
        "BURST_FPS=1",
    ]
    for key in required_keys:
        assert key in content, f"Falta variable ideal Dahua '{key}' en edge_client/.env.example"

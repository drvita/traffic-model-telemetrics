from __future__ import annotations

import numpy as np

from src.capture.dahua_events import DahuaEvent, DahuaEventSubscriber, parse_event_line
from src.capture.rtsp_reader import RTSPReader
from src.config.settings import load_settings


class FakeCapture:
    def __init__(self, source, behaviors):
        self.source = source
        self.behaviors = list(behaviors)
        self.released = False
        self.opened = True

    def isOpened(self):
        return self.opened

    def read(self):
        if not self.behaviors:
            return False, None
        item = self.behaviors.pop(0)
        if item is None:
            return False, None
        return True, item

    def release(self):
        self.released = True
        self.opened = False


def test_rtsp_reader_uses_webcam_when_rtsp_unconfigured():
    settings = load_settings({})
    opened_sources = []
    frame_ok = np.zeros((480, 640, 3), dtype=np.uint8)

    def factory(src):
        opened_sources.append(src)
        return FakeCapture(src, [frame_ok])

    reader = RTSPReader(channel=1, settings=settings, capture_factory=factory)
    assert reader.open() is True
    assert opened_sources == [0]
    ok, frame = reader.read_frame()
    assert ok is True
    assert frame is not None
    assert reader.is_online is True
    reader.close()


def test_rtsp_reader_uses_substream_and_reconnects_with_backoff():
    settings = load_settings(
        {
            "RTSP_HOSTNAME": "192.168.1.50",
            "RTSP_USER": "admin",
            "RTSP_PASS": "pass",
            "RTSP_CAMS": "6",
        }
    )
    opened_sources = []
    sleeps = []
    frame_ok = np.ones((360, 640, 3), dtype=np.uint8)
    attempts = [
        FakeCapture("attempt1", [None]),
        FakeCapture("attempt2", [None]),
        FakeCapture("attempt3", [frame_ok]),
    ]

    def factory(src):
        opened_sources.append(src)
        return attempts.pop(0)

    reader = RTSPReader(
        channel=6,
        settings=settings,
        capture_factory=factory,
        sleep_fn=sleeps.append,
        base_backoff=0.5,
        max_backoff=4.0,
    )
    assert reader.open() is True
    assert opened_sources[0] == "rtsp://admin:pass@192.168.1.50/cam/realmonitor?channel=6&subtype=1"

    ok, frame = reader.read_frame(max_reconnect_attempts=3)
    assert ok is True
    assert frame is not None
    assert reader.is_online is True
    assert len(sleeps) >= 2
    assert sleeps[0] == 0.5
    assert sleeps[1] == 1.0
    reader.close()


def test_rtsp_reader_capture_hd_frame_mainstream_and_webcam():
    # 1) Modo Dahua RTSP -> snapshot.cgi o subtype=0
    settings_dahua = load_settings(
        {
            "RTSP_HOSTNAME": "192.168.1.50",
            "RTSP_USER": "admin",
            "RTSP_PASS": "pass",
        }
    )
    opened_hd = []
    hd_frame = np.full((1080, 1920, 3), 120, dtype=np.uint8)

    def hd_factory(src):
        opened_hd.append(src)
        return FakeCapture(src, [hd_frame])

    reader_dahua = RTSPReader(channel=4, settings=settings_dahua, capture_factory=hd_factory)
    captured = reader_dahua.capture_hd_frame()
    assert captured is not None
    assert captured.shape == (1080, 1920, 3)
    assert any("channel=4&subtype=0" in str(s) for s in opened_hd)

    # 2) Modo Webcam -> reutiliza lectura local sin intentar RTSP
    settings_webcam = load_settings({})
    webcam_frame = np.full((720, 1280, 3), 200, dtype=np.uint8)
    reader_webcam = RTSPReader(
        channel=1,
        settings=settings_webcam,
        capture_factory=lambda src: FakeCapture(src, [webcam_frame]),
    )
    reader_webcam.open()
    captured_webcam = reader_webcam.capture_hd_frame()
    assert captured_webcam is not None
    assert captured_webcam.shape == (720, 1280, 3)
    reader_webcam.close()


def test_dahua_event_parser_and_webcam_skip():
    ev_human = parse_event_line("Code=SmartMotionHuman;action=Start;index=5;data={}")
    assert ev_human == DahuaEvent(
        code="SmartMotionHuman",
        action="Start",
        index=5,
        camera_channel=6,
        raw="Code=SmartMotionHuman;action=Start;index=5;data={}",
    )

    ev_motion = parse_event_line("Code=VideoMotion;action=Start;index=0")
    assert ev_motion is not None
    assert ev_motion.camera_channel == 1

    assert parse_event_line("Content-Length: 128") is None
    assert parse_event_line("--myboundary") is None
    assert parse_event_line("   ") is None

    # En modo webcam no debe abrir suscripción HTTP hacia el XVR
    webcam_settings = load_settings({})
    called = []
    subscriber = DahuaEventSubscriber(
        settings=webcam_settings,
        on_event=called.append,
    )
    assert subscriber.listen_once() is False
    assert called == []


def test_dahua_event_subscriber_dispatches_actionable_start_events():
    class FakeResponse:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def iter_lines(self):
            return [
                b"--myboundary",
                b"Content-Type: text/plain",
                b"Code=SmartMotionHuman;action=Start;index=3",
                b"Code=SmartMotionHuman;action=Stop;index=3",
                b"Code=VideoLoss;action=Start;index=1",
                b"Code=VideoMotion;action=Start;index=0",
            ]

    class FakeSession:
        def __init__(self):
            self.requested_urls = []

        def get(self, url, **kwargs):
            self.requested_urls.append(url)
            return FakeResponse()

    settings = load_settings(
        {
            "RTSP_HOSTNAME": "192.168.1.50",
            "RTSP_USER": "admin",
            "RTSP_PASS": "pass",
        }
    )
    dispatched = []
    session = FakeSession()
    subscriber = DahuaEventSubscriber(
        settings=settings,
        on_event=dispatched.append,
        http_session=session,
    )
    assert subscriber.listen_once() is True
    assert len(session.requested_urls) == 1
    assert "/cgi-bin/eventManager.cgi" in session.requested_urls[0]
    assert [ev.camera_channel for ev in dispatched] == [4, 1]
    assert [ev.code for ev in dispatched] == ["SmartMotionHuman", "VideoMotion"]


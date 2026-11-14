from __future__ import annotations

import numpy as np

from src.vision.motion_filter import MotionFilter


def _static_frame(bg_val: int = 40) -> np.ndarray:
    return np.full((240, 320, 3), bg_val, dtype=np.uint8)


def _moving_frame(x: int, y: int, w: int = 80, h: int = 100, bg_val: int = 40) -> np.ndarray:
    frame = _static_frame(bg_val=bg_val)
    frame[y : y + h, x : x + w] = (230, 230, 230)
    return frame


def test_motion_filter_ignores_static_frames():
    clock = [100.0]
    mf = MotionFilter(
        channel=1,
        area_minima=1500,
        debounce_seconds=4.0,
        burst_size=3,
        resize=(320, 240),
        time_fn=lambda: clock[0],
    )

    for _ in range(10):
        res = mf.apply(_static_frame())
        assert res.motion_detected is False
        assert res.burst_ready is False
        assert res.bboxes == []


def test_motion_filter_detects_motion_above_min_area_and_enforces_debounce():
    clock = [100.0]
    mf = MotionFilter(
        channel=1,
        area_minima=1500,
        debounce_seconds=4.0,
        burst_size=3,
        resize=(320, 240),
        time_fn=lambda: clock[0],
    )

    # Calibrar fondo con frames estáticos
    for _ in range(5):
        clock[0] += 0.1
        mf.apply(_static_frame())

    # Introducir objeto en movimiento grande (área = 80*100 = 8000 >= 1500)
    bursts = []
    for step in range(3):
        clock[0] += 0.1
        res = mf.apply(_moving_frame(x=40 + step * 15, y=60))
        assert res.motion_detected is True
        assert res.max_area >= 1500
        assert len(res.bboxes) >= 1
        if res.burst_ready:
            bursts.append(res.burst_frames)

    assert len(bursts) == 1
    assert len(bursts[0]) == 3

    # Dentro de la ventana de debounce (< 4.0s): no debe disparar otra ráfaga
    for step in range(4):
        clock[0] += 0.5
        res = mf.apply(_moving_frame(x=120 + step * 10, y=60))
        assert res.burst_ready is False

    # Pasada la ventana de debounce (> 4.0s): debe volver a armar y emitir ráfaga
    clock[0] += 5.0
    re_bursts = []
    for step in range(3):
        clock[0] += 0.1
        res = mf.apply(_moving_frame(x=180 + step * 15, y=60))
        if res.burst_ready:
            re_bursts.append(res.burst_frames)

    assert len(re_bursts) == 1
    assert len(re_bursts[0]) == 3


def test_motion_filter_ignores_small_noise_below_min_area():
    clock = [100.0]
    mf = MotionFilter(
        channel=1,
        area_minima=1500,
        debounce_seconds=4.0,
        burst_size=3,
        resize=(320, 240),
        time_fn=lambda: clock[0],
    )
    for _ in range(5):
        mf.apply(_static_frame())

    # Ruido pequeño (10x10 = 100 px << 1500)
    noisy = _moving_frame(x=50, y=50, w=10, h=10)
    res = mf.apply(noisy)
    assert res.motion_detected is False
    assert res.burst_ready is False

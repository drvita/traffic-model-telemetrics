from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Optional

import cv2
import numpy as np


@dataclass
class MotionResult:
    motion_detected: bool
    bboxes: list[tuple[int, int, int, int]] = field(default_factory=list)
    max_area: float = 0.0
    burst_ready: bool = False
    burst_frames: list[np.ndarray] = field(default_factory=list)
    processed_frame: Optional[np.ndarray] = None


class MotionFilter:
    """Filtro ligero MOG2 + morfología + debounce por cámara para Etapa 1 del edge."""

    def __init__(
        self,
        channel: int = 1,
        area_minima: int = 1500,
        debounce_seconds: float = 4.0,
        burst_size: int = 6,
        resize: Optional[tuple[int, int]] = (640, 640),
        time_fn: Optional[Callable[[], float]] = None,
    ) -> None:
        self.channel = int(channel)
        self.area_minima = int(area_minima)
        self.debounce_seconds = float(debounce_seconds)
        self.burst_size = max(1, int(burst_size))
        self.resize = resize
        self._time_fn = time_fn or time.monotonic

        self._bg_subtractor = cv2.createBackgroundSubtractorMOG2(
            history=500,
            varThreshold=25,
            detectShadows=True,
        )
        self._kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))

        self._frame_count = 0
        self._last_trigger_ts = -self.debounce_seconds
        self._collecting_burst = False
        self._burst_buffer: list[np.ndarray] = []

    def reset(self) -> None:
        """Limpia buffers acumulados tras cerrar un evento y reinicia la ventana de debounce."""
        self._collecting_burst = False
        self._burst_buffer = []
        self._last_trigger_ts = float(self._time_fn())

    def apply(self, frame: np.ndarray) -> MotionResult:
        """Evalúa un frame entrante y retorna movimiento y ráfaga lista cuando aplica."""
        if frame is None or frame.size == 0:
            return MotionResult(motion_detected=False)

        if self.resize is not None:
            frame_proc = cv2.resize(frame, self.resize)
        else:
            frame_proc = frame.copy()

        self._frame_count += 1
        fg_mask = self._bg_subtractor.apply(frame_proc)

        if self._frame_count == 1:
            return MotionResult(
                motion_detected=False,
                processed_frame=frame_proc,
            )

        _, fg_mask = cv2.threshold(fg_mask, 200, 255, cv2.THRESH_BINARY)
        fg_mask = cv2.morphologyEx(fg_mask, cv2.MORPH_OPEN, self._kernel)
        fg_mask = cv2.dilate(fg_mask, self._kernel, iterations=2)

        contours, _ = cv2.findContours(fg_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        bboxes: list[tuple[int, int, int, int]] = []
        max_area = 0.0
        for contour in contours:
            area = float(cv2.contourArea(contour))
            if area >= self.area_minima:
                x, y, w, h = cv2.boundingRect(contour)
                bboxes.append((int(x), int(y), int(w), int(h)))
                if area > max_area:
                    max_area = area

        motion_detected = len(bboxes) > 0
        now = float(self._time_fn())

        if (
            motion_detected
            and not self._collecting_burst
            and (now - self._last_trigger_ts) >= self.debounce_seconds
        ):
            self._collecting_burst = True
            self._burst_buffer = []

        burst_ready = False
        burst_frames: list[np.ndarray] = []
        if self._collecting_burst:
            self._burst_buffer.append(frame_proc.copy())
            if len(self._burst_buffer) >= self.burst_size:
                burst_ready = True
                burst_frames = list(self._burst_buffer)
                self._burst_buffer = []
                self._collecting_burst = False
                self._last_trigger_ts = now

        return MotionResult(
            motion_detected=motion_detected,
            bboxes=bboxes,
            max_area=max_area,
            burst_ready=burst_ready,
            burst_frames=burst_frames,
            processed_frame=frame_proc,
        )

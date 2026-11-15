from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional

import numpy as np


@dataclass(frozen=True)
class PreRollFrame:
    """Instantánea histórica en RAM muestreada antes de confirmar humano."""

    frame: np.ndarray
    captured_at: str
    mono_ts: float


class PreRollBuffer:
    """Ring buffer thread-safe en RAM por cámara que retiene los últimos N segundos a M FPS."""

    def __init__(
        self,
        seconds: int = 3,
        fps: int = 1,
        time_fn: Callable[[], float] = time.monotonic,
        utc_now_fn: Optional[Callable[[], str]] = None,
    ) -> None:
        self.seconds = max(0, int(seconds))
        self.fps = max(1, int(fps))
        self.capacity = self.seconds * self.fps
        self.sample_interval = 1.0 / float(self.fps)
        self._time_fn = time_fn
        self._utc_now_fn = utc_now_fn or (lambda: datetime.now(timezone.utc).isoformat())
        self._lock = threading.Lock()
        self._buffer: deque[PreRollFrame] = deque(maxlen=max(1, self.capacity))
        self._last_sample_mono: Optional[float] = None

    def push(self, frame: Optional[np.ndarray], captured_at: Optional[str] = None) -> bool:
        """Almacena una copia del frame respetando el intervalo 1/fps para no saturar memoria."""
        if (
            self.capacity <= 0
            or frame is None
            or not isinstance(frame, np.ndarray)
            or frame.size == 0
        ):
            return False

        with self._lock:
            now_mono = float(self._time_fn())
            if (
                self._last_sample_mono is not None
                and (now_mono - self._last_sample_mono) < (self.sample_interval - 1e-6)
            ):
                return False

            ts_iso = str(captured_at) if captured_at else str(self._utc_now_fn())
            self._last_sample_mono = now_mono
            self._buffer.append(
                PreRollFrame(
                    frame=frame.copy(),
                    captured_at=ts_iso,
                    mono_ts=now_mono,
                )
            )
            return True

    def snapshot_recent(self, max_age_seconds: Optional[float] = None) -> list[PreRollFrame]:
        """Retorna frames cronológicos (T-N .. T-1) descartando registros obsoletos."""
        if self.capacity <= 0:
            return []

        max_age = float(self.seconds) + 5.0 if max_age_seconds is None else max(0.0, float(max_age_seconds))
        with self._lock:
            now_mono = float(self._time_fn())
            return [
                item
                for item in self._buffer
                if 0.0 <= (now_mono - item.mono_ts) <= max_age
            ]

    def clear(self) -> None:
        """Limpia el historial del canal al concluir una ráfaga para evitar reutilización."""
        with self._lock:
            self._buffer.clear()
            self._last_sample_mono = None

    def __len__(self) -> int:
        with self._lock:
            return len(self._buffer)

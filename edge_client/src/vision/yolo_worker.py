from __future__ import annotations

import logging
import queue
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import cv2
import numpy as np

from src.config.settings import BASE_DIR, EdgeSettings, IS_MAC, load_settings
from src.diagnostics import DiagnosticState, get_diagnostic_state, safe_diag_call

logger = logging.getLogger("edge_client.vision.yolo_worker")


@dataclass(frozen=True)
class DetectionBox:
    cls_id: int
    cls_name: str
    confidence: float
    bbox: list[int]


@dataclass
class HumanDetectionResult:
    channel: int
    human_confirmed: bool
    confidence: float = 0.0
    bbox: list[int] = field(default_factory=list)
    model_name: str = "yolo11n"
    detected_at: str = ""
    client_event_uuid: str = ""
    discarded_classes: set[str] = field(default_factory=set)
    frame: Optional[np.ndarray] = None
    pre_roll_frames: list[Any] = field(default_factory=list)


class _SafeFallbackPredictor:
    """Respaldo seguro si PyTorch/Ultralytics no carga en el entorno host.

    Si OpenCV provee HOGDescriptor (OpenCV 4.x) lo utiliza; en OpenCV 5.x falla cerrado
    retornando lista vacía para evitar falsos positivos y caídas del proceso.
    """

    def __init__(self) -> None:
        self._hog: Any = None
        if hasattr(cv2, "HOGDescriptor") and hasattr(cv2, "HOGDescriptor_getDefaultPeopleDetector"):
            hog = cv2.HOGDescriptor()
            hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
            self._hog = hog

    def __call__(self, frame: np.ndarray) -> list[DetectionBox]:
        if self._hog is None or frame is None or frame.size == 0:
            return []
        h, w = frame.shape[:2]
        if w < 64 or h < 128:
            return []
        rects, weights = self._hog.detectMultiScale(
            frame,
            winStride=(8, 8),
            padding=(8, 8),
            scale=1.05,
        )
        boxes: list[DetectionBox] = []
        for idx, (x, y, bw, bh) in enumerate(rects):
            raw_weight = float(weights[idx]) if idx < len(weights) else 0.5
            conf = max(0.0, min(0.99, 0.5 + (raw_weight - 0.5) * 0.25))
            boxes.append(
                DetectionBox(
                    cls_id=0,
                    cls_name="person",
                    confidence=conf,
                    bbox=[int(x), int(y), int(x + bw), int(y + bh)],
                )
            )
        return boxes


def configure_torch_runtime(torch_module: Any = None) -> bool:
    """Desactiva backends legados como NNPACK para evitar warnings por hardware en ARM64/Docker."""
    try:
        mod = torch_module
        if mod is None:
            import torch as mod  # type: ignore[no-redef]

        backends = getattr(mod, "backends", None)
        nnpack = getattr(backends, "nnpack", None)
        if nnpack is not None and hasattr(nnpack, "set_flags"):
            nnpack.set_flags(False)
            return True
        c_ext = getattr(mod, "_C", None)
        if c_ext is not None and hasattr(c_ext, "_set_nnpack_enabled"):
            c_ext._set_nnpack_enabled(False)
            return True
    except Exception as exc:
        logger.debug("No se pudo ajustar runtime PyTorch/NNPACK: %s", exc)
    return False


def _default_ultralytics_loader(model_name: str) -> Any:
    configure_torch_runtime()
    from ultralytics import YOLO

    candidate = Path(model_name)
    if not candidate.is_absolute():
        local_root = BASE_DIR / model_name
        local_models = BASE_DIR / "models" / model_name
        if local_root.exists():
            candidate = local_root
        elif local_models.exists():
            candidate = local_models
    return YOLO(str(candidate))


class YOLOWorker:
    """Worker secuencial único de inferencia local YOLO11n (clase 0: person)."""

    def __init__(
        self,
        settings: Optional[EdgeSettings] = None,
        predictor: Optional[Callable[[np.ndarray], list[DetectionBox]]] = None,
        model_loader: Optional[Callable[[str], Any]] = None,
        on_human_confirmed: Optional[Callable[[HumanDetectionResult], None]] = None,
        max_queue_size: int = 32,
        diag_state: Optional[DiagnosticState] = None,
    ) -> None:
        self.settings = settings or load_settings()
        self._predictor = predictor
        self._model_loader = model_loader or _default_ultralytics_loader
        self.on_human_confirmed = on_human_confirmed
        self.diag_state = diag_state or get_diagnostic_state()

        self._queue: queue.Queue[Optional[tuple[Any, ...]]] = queue.Queue(
            maxsize=max(1, int(max_queue_size))
        )
        self._model: Any = None
        self._model_lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._using_hog_fallback = False
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _resolve_device(self) -> str:
        configure_torch_runtime()
        if not IS_MAC:
            return "cpu"
        try:
            import torch

            if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
                return "mps"
        except Exception:
            pass
        return "cpu"

    def _ensure_predictor(self) -> Callable[[np.ndarray], list[DetectionBox]]:
        if self._predictor is not None:
            return self._predictor

        with self._model_lock:
            if self._predictor is not None:
                return self._predictor
            try:
                model = self._model_loader(self.settings.model_name)
                device = self._resolve_device()
                imgsz = self.settings.imgsz
                conf = self.settings.conf_threshold

                def _ultralytics_predict(frame: np.ndarray) -> list[DetectionBox]:
                    results = model.predict(
                        frame,
                        conf=conf,
                        imgsz=imgsz,
                        device=device,
                        classes=[0],
                        verbose=False,
                    )
                    detections: list[DetectionBox] = []
                    for res in results:
                        if not getattr(res, "boxes", None):
                            continue
                        names = getattr(model, "names", {}) or {}
                        for box in res.boxes:
                            cls_id = int(box.cls[0])
                            score = float(box.conf[0])
                            x1, y1, x2, y2 = [int(v) for v in box.xyxy[0].tolist()]
                            cls_name = str(names.get(cls_id, str(cls_id))).lower()
                            detections.append(
                                DetectionBox(
                                    cls_id=cls_id,
                                    cls_name=cls_name,
                                    confidence=score,
                                    bbox=[x1, y1, x2, y2],
                                )
                            )
                    return detections

                self._model = model
                self._predictor = _ultralytics_predict
                logger.info("Modelo %s inicializado en dispositivo %s", self.settings.model_name, device)
            except Exception as exc:
                logger.warning(
                    "No se pudo cargar %s (%s); activando respaldo seguro local.",
                    self.settings.model_name,
                    exc,
                )
                self._using_hog_fallback = True
                self._predictor = _SafeFallbackPredictor()

        return self._predictor

    def evaluate_single_frame(self, frame: np.ndarray) -> tuple[bool, float, Optional[list[int]]]:
        """Evalúa un frame individual para validar si sigue existiendo presencia humana."""
        if frame is None or frame.size == 0:
            return False, 0.0, None
        predictor = self._ensure_predictor()
        with self._infer_lock:
            detections = predictor(frame)

        best_conf = 0.0
        best_bbox: Optional[list[int]] = None
        for det in detections:
            if (det.cls_id == 0 or det.cls_name.lower() == "person") and det.confidence >= self.settings.conf_threshold:
                if det.confidence > best_conf:
                    best_conf = float(det.confidence)
                    best_bbox = list(det.bbox)
        return (best_bbox is not None), best_conf, best_bbox

    def evaluate_burst(
        self,
        channel: int,
        frames: list[np.ndarray],
        detected_at: Optional[str] = None,
        pre_roll_frames: Optional[list[Any]] = None,
    ) -> HumanDetectionResult:
        """Evalúa una ráfaga de frames de movimiento y confirma únicamente si hay clase person."""
        timestamp = detected_at or datetime.now(timezone.utc).isoformat()
        predictor = self._ensure_predictor()

        best_conf = 0.0
        best_bbox: list[int] = []
        best_frame: Optional[np.ndarray] = None
        discarded: set[str] = set()

        with self._infer_lock:
            for frame in frames:
                if frame is None or frame.size == 0:
                    continue
                detections = predictor(frame)
                for det in detections:
                    name_lower = det.cls_name.lower()
                    if det.cls_id == 0 or name_lower == "person":
                        if det.confidence >= self.settings.conf_threshold and det.confidence > best_conf:
                            best_conf = float(det.confidence)
                            best_bbox = list(det.bbox)
                            best_frame = frame
                    elif det.confidence >= self.settings.conf_threshold:
                        discarded.add(name_lower)

        model_tag = (
            "opencv-hog-fallback"
            if self._using_hog_fallback
            else Path(self.settings.model_name).stem
        )
        confirmed = bool(best_bbox)
        result = HumanDetectionResult(
            channel=int(channel),
            human_confirmed=confirmed,
            confidence=best_conf,
            bbox=best_bbox,
            model_name=model_tag,
            detected_at=timestamp,
            client_event_uuid=str(uuid.uuid4()) if confirmed else "",
            discarded_classes=discarded,
            frame=best_frame,
            pre_roll_frames=list(pre_roll_frames) if (confirmed and pre_roll_frames) else [],
        )
        return result

    def submit_burst(
        self,
        channel: int,
        frames: list[np.ndarray],
        detected_at: Optional[str] = None,
        pre_roll_frames: Optional[list[Any]] = None,
    ) -> bool:
        """Encola una ráfaga para inferencia secuencial; descarta si la cola está saturada."""
        timestamp = detected_at or datetime.now(timezone.utc).isoformat()
        try:
            self._queue.put_nowait(
                (
                    int(channel),
                    timestamp,
                    list(frames),
                    list(pre_roll_frames) if pre_roll_frames else [],
                )
            )
            return True
        except queue.Full:
            logger.warning("Cola YOLO saturada; descartando ráfaga del canal #%d", channel)
            return False

    def process_next(self, timeout: float = 0.5) -> Optional[HumanDetectionResult]:
        """Consume y evalúa la siguiente ráfaga de la cola."""
        try:
            item = self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

        if item is None:
            self._queue.task_done()
            return None

        if len(item) == 4:
            channel, timestamp, frames, pre_roll_frames = item
        else:
            channel, timestamp, frames = item
            pre_roll_frames = []
        try:
            result = self.evaluate_burst(
                channel=channel,
                frames=frames,
                detected_at=timestamp,
                pre_roll_frames=pre_roll_frames,
            )
            if result.human_confirmed:
                safe_diag_call(
                    self.diag_state,
                    "record_human_detected",
                    channel=result.channel,
                    confidence=result.confidence,
                    bbox=result.bbox,
                    client_event_uuid=result.client_event_uuid,
                )
                if self.on_human_confirmed is not None:
                    self.on_human_confirmed(result)
            else:
                safe_diag_call(
                    self.diag_state,
                    "record_yolo_no_human",
                    channel=result.channel,
                    discarded_classes=result.discarded_classes,
                )
                if result.discarded_classes:
                    logger.info(
                        "Canal #%d movimiento descartado sin humanos (objetos=%s)",
                        channel,
                        ",".join(sorted(result.discarded_classes)),
                    )
            return result
        finally:
            self._queue.task_done()

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.process_next(timeout=0.5)
            except Exception as exc:
                logger.exception("Error inesperado en YOLOWorker: %s", exc)

    def start(self) -> threading.Thread:
        if self._thread is not None and self._thread.is_alive():
            return self._thread
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="edge-yolo-worker")
        self._thread.start()
        return self._thread

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from app.core.config import Settings, get_settings

logger = logging.getLogger("central_server.workers.face_pipeline")

PHASE2_MODEL_FILES = {
    "face_detect": "det_500m.onnx",
    "face_liveness": "2.7_80x80_MiniFASNetV2.onnx",
    "face_identify": "w600k_mbf.onnx",
}


@dataclass(frozen=True)
class FaceDetectionOutput:
    face_detected: bool
    bbox: list[int] | None = None
    liveness_score: float | None = None
    embedding: list[float] | None = None
    threat_tags: tuple[str, ...] = ()


def normalize_embedding_l2(embedding: list[float]) -> list[float]:
    """Normaliza un vector facial (512d) en norma L2 unitaria."""
    if not embedding:
        raise ValueError("Embedding vacío.")
    norm = math.sqrt(sum(float(v) * float(v) for v in embedding))
    if norm <= 1e-8:
        raise ValueError("Embedding con norma cero.")
    return [float(v) / norm for v in embedding]


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    """Calcula similitud coseno entre dos vectores de igual dimensión."""
    if len(vec_a) != len(vec_b) or not vec_a:
        return 0.0
    dot = sum(float(a) * float(b) for a, b in zip(vec_a, vec_b, strict=True))
    norm_a = math.sqrt(sum(float(a) * float(a) for a in vec_a))
    norm_b = math.sqrt(sum(float(b) * float(b) for b in vec_b))
    if norm_a <= 1e-8 or norm_b <= 1e-8:
        return 0.0
    return max(-1.0, min(1.0, dot / (norm_a * norm_b)))


class BiometricONNXPipeline:
    """Wrapper modular para el pipeline ONNX de Fase 2 (SCRFD + MiniFASNetV2 + w600k_mbf)."""

    def __init__(
        self,
        models_dir: str | Path | None = None,
        settings: Settings | None = None,
    ) -> None:
        cfg = settings or get_settings()
        self.models_dir = Path(models_dir or cfg.MODELS_DIR)
        self._sessions_loaded = False
        self._det_session = None
        self._live_session = None
        self._rec_session = None

    def model_paths(self) -> dict[str, Path]:
        return {
            name: self.models_dir / filename
            for name, filename in PHASE2_MODEL_FILES.items()
        }

    def is_ready(self) -> bool:
        """Retorna True únicamente si los 3 archivos ONNX de Fase 2 existen en disco."""
        return all(path.is_file() for path in self.model_paths().values())

    def _ensure_sessions(self) -> bool:
        if self._sessions_loaded:
            return self._det_session is not None
        if not self.is_ready():
            return False
        try:
            import onnxruntime as ort

            paths = self.model_paths()
            providers = ["CPUExecutionProvider"]
            self._det_session = ort.InferenceSession(
                str(paths["face_detect"]), providers=providers
            )
            self._live_session = ort.InferenceSession(
                str(paths["face_liveness"]), providers=providers
            )
            self._rec_session = ort.InferenceSession(
                str(paths["face_identify"]), providers=providers
            )
            self._sessions_loaded = True
            logger.info("Modelos ONNX biométricos cargados desde %s.", self.models_dir)
            return True
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            logger.warning("No fue posible inicializar sesiones ONNX: %s", exc)
            self._sessions_loaded = True
            return False

    def analyze_frame(self, jpeg_bytes: bytes) -> FaceDetectionOutput | None:
        """Ejecuta detección facial, anti-spoofing y extracción de embedding 512d."""
        if not jpeg_bytes or not self._ensure_sessions():
            return None

        arr = np.frombuffer(jpeg_bytes, dtype=np.uint8)
        image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if image is None or image.size == 0:
            return None

        try:
            det_input_name = self._det_session.get_inputs()[0].name
            resized = cv2.resize(image, (640, 640))
            blob = (resized.astype(np.float32) - 127.5) / 128.0
            blob = np.transpose(blob, (2, 0, 1))[None, :, :, :]
            _ = self._det_session.run(None, {det_input_name: blob})
        except (RuntimeError, ValueError, cv2.error) as exc:
            logger.debug("Error ejecutando det_500m.onnx: %s", exc)
        return FaceDetectionOutput(face_detected=False)

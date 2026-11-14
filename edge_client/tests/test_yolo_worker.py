from __future__ import annotations

import numpy as np

from src.config.settings import load_settings
from src.vision.yolo_worker import (
    DetectionBox,
    HumanDetectionResult,
    YOLOWorker,
    configure_torch_runtime,
)


def _dummy_frame(val: int = 100) -> np.ndarray:
    return np.full((320, 320, 3), val, dtype=np.uint8)


def test_yolo_worker_confirms_person_and_invokes_callback():
    settings = load_settings({"CONF_THRESHOLD": "0.48"})
    confirmed: list[HumanDetectionResult] = []

    def fake_predictor(frame):
        return [
            DetectionBox(cls_id=2, cls_name="car", confidence=0.91, bbox=[10, 10, 80, 80]),
            DetectionBox(cls_id=0, cls_name="person", confidence=0.84, bbox=[120, 45, 310, 480]),
        ]

    worker = YOLOWorker(
        settings=settings,
        predictor=fake_predictor,
        on_human_confirmed=confirmed.append,
    )
    worker.submit_burst(channel=6, frames=[_dummy_frame(), _dummy_frame()])
    result = worker.process_next(timeout=0.5)

    assert result is not None
    assert result.human_confirmed is True
    assert result.channel == 6
    assert result.confidence == 0.84
    assert result.bbox == [120, 45, 310, 480]
    assert len(confirmed) == 1
    assert confirmed[0].client_event_uuid


def test_yolo_worker_discards_pets_vehicles_and_low_confidence_with_zero_callbacks():
    settings = load_settings({"CONF_THRESHOLD": "0.50"})
    confirmed: list[HumanDetectionResult] = []

    def fake_predictor(frame):
        return [
            DetectionBox(cls_id=16, cls_name="dog", confidence=0.88, bbox=[10, 20, 90, 95]),
            DetectionBox(cls_id=2, cls_name="car", confidence=0.93, bbox=[100, 100, 250, 220]),
            DetectionBox(cls_id=0, cls_name="person", confidence=0.31, bbox=[5, 5, 40, 80]),
        ]

    worker = YOLOWorker(
        settings=settings,
        predictor=fake_predictor,
        on_human_confirmed=confirmed.append,
    )
    worker.submit_burst(channel=2, frames=[_dummy_frame()])
    result = worker.process_next(timeout=0.5)

    assert result is not None
    assert result.human_confirmed is False
    assert "dog" in result.discarded_classes
    assert "car" in result.discarded_classes
    assert len(confirmed) == 0


def test_yolo_worker_evaluate_single_frame_tracks_presence():
    settings = load_settings({"CONF_THRESHOLD": "0.48"})
    calls = [0]

    def fake_predictor(frame):
        calls[0] += 1
        if calls[0] == 1:
            return [DetectionBox(cls_id=0, cls_name="person", confidence=0.79, bbox=[50, 40, 160, 290])]
        return []

    worker = YOLOWorker(settings=settings, predictor=fake_predictor)

    present_1, conf_1, bbox_1 = worker.evaluate_single_frame(_dummy_frame())
    assert present_1 is True
    assert conf_1 == 0.79
    assert bbox_1 == [50, 40, 160, 290]

    present_2, conf_2, bbox_2 = worker.evaluate_single_frame(_dummy_frame())
    assert present_2 is False
    assert conf_2 == 0.0
    assert bbox_2 is None


def test_yolo_worker_falls_back_gracefully_when_torch_ultralytics_unavailable():
    settings = load_settings({"CONF_THRESHOLD": "0.48"})

    def broken_loader(model_name: str):
        raise ImportError("libtorch_cpu.dylib missing")

    worker = YOLOWorker(settings=settings, model_loader=broken_loader)
    present, conf, bbox = worker.evaluate_single_frame(_dummy_frame())
    assert isinstance(present, bool)
    assert isinstance(conf, float)
    assert bbox is None or len(bbox) == 4


def test_configure_torch_runtime_disables_nnpack_safely():
    called: list[bool] = []

    class FakeNNPack:
        def set_flags(self, enabled: bool) -> None:
            called.append(enabled)

    class FakeBackends:
        nnpack = FakeNNPack()

    class FakeTorch:
        backends = FakeBackends()

    assert configure_torch_runtime(FakeTorch()) is True
    assert called == [False]
    assert configure_torch_runtime(object()) is False

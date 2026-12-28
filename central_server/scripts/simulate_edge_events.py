"""Simulador de ráfagas Edge con imágenes JPEG sintéticas para demos sin cámara RTSP.

Ejemplo de uso contra central_server local:
    python scripts/simulate_edge_events.py \
        --base-url http://localhost:8000 \
        --device-id dev-mac-webcam-001 \
        --api-key dev-edge-api-key \
        --frames 3
"""

from __future__ import annotations

import argparse
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import cv2
import httpx
import numpy as np


@dataclass(frozen=True)
class SimulatedScenario:
    risk_tier: str
    camera_channel: int
    confidence: float
    person_present_final: bool
    banner_bgr: tuple[int, int, int]
    label: str


DEFAULT_SCENARIOS: tuple[SimulatedScenario, ...] = (
    SimulatedScenario(
        risk_tier="LOW",
        camera_channel=1,
        confidence=0.62,
        person_present_final=False,
        banner_bgr=(199, 132, 2),  # #0284C7 en BGR
        label="LOW - TRANSIT / EXITED",
    ),
    SimulatedScenario(
        risk_tier="MEDIUM",
        camera_channel=4,
        confidence=0.79,
        person_present_final=True,
        banner_bgr=(6, 119, 217),  # #D97706 en BGR
        label="MEDIUM - PERIMETER CHECK",
    ),
    SimulatedScenario(
        risk_tier="HIGH",
        camera_channel=6,
        confidence=0.94,
        person_present_final=True,
        banner_bgr=(12, 88, 234),  # #EA580C en BGR
        label="HIGH - UNIDENTIFIED PERSON",
    ),
)


def generate_synthetic_frame(
    *,
    camera_channel: int,
    risk_tier: str,
    sequence_number: int,
    total_frames: int,
    captured_at: datetime,
    banner_bgr: tuple[int, int, int],
    label: str,
    width: int = 640,
    height: int = 360,
) -> bytes:
    """Genera una imagen JPEG sintética limpia con estética SOC para pruebas."""
    frame = np.full((height, width, 3), (20, 15, 11), dtype=np.uint8)  # #0B0F14 BGR

    # Retícula táctica sutil
    for x in range(0, width, 40):
        cv2.line(frame, (x, 0), (x, height), (34, 26, 19), 1)
    for y in range(0, height, 40):
        cv2.line(frame, (0, y), (width, y), (34, 26, 19), 1)

    # Barra superior sólida con color del nivel de riesgo (sin degradados)
    cv2.rectangle(frame, (0, 0), (width, 46), banner_bgr, -1)
    cv2.putText(
        frame,
        f"SMART SURVEILLANCE DEMO | CAM-{camera_channel:02d} | {label}",
        (16, 30),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.58,
        (255, 255, 255),
        2,
        cv2.LINE_AA,
    )

    # Silueta sintética de persona y bounding box
    shift = (sequence_number - 1) * 18
    bx1, by1, bx2, by2 = 220 + shift, 92, 340 + shift, 295
    cv2.rectangle(frame, (bx1, by1), (bx2, by2), (212, 182, 6), 2)  # #06B6D4 BGR
    cv2.circle(frame, ((bx1 + bx2) // 2, by1 + 36), 22, (160, 170, 180), -1)
    cv2.rectangle(frame, (bx1 + 26, by1 + 64), (bx2 - 26, by2 - 14), (110, 120, 130), -1)
    cv2.putText(
        frame,
        f"person [{risk_tier}]",
        (bx1, by1 - 8),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.52,
        (212, 182, 6),
        1,
        cv2.LINE_AA,
    )

    # Pie con timestamp ISO 8601 y progreso de ráfaga
    ts_str = captured_at.astimezone(UTC).isoformat()
    cv2.rectangle(frame, (0, height - 34), (width, height), (34, 26, 19), -1)
    cv2.putText(
        frame,
        f"UTC {ts_str}   FRAME {sequence_number:02d}/{total_frames:02d}",
        (16, height - 11),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.5,
        (220, 226, 232),
        1,
        cv2.LINE_AA,
    )

    ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise RuntimeError("No se pudo codificar la imagen JPEG sintética.")
    return encoded.tobytes()


def send_simulated_event(
    client: httpx.Client,
    *,
    device_id: str,
    api_key: str,
    scenario: SimulatedScenario,
    frames_count: int = 3,
    base_url: str = "",
) -> dict[str, Any]:
    """Envía un evento y su ráfaga de frames sintéticos igual que edge_client."""
    if frames_count < 1:
        raise ValueError("frames_count debe ser >= 1.")

    now = datetime.now(UTC)
    headers = {
        "X-Device-Id": device_id,
        "X-Api-Key": api_key,
    }
    prefix = base_url.rstrip("/")

    create_resp = client.post(
        f"{prefix}/api/v1/events",
        headers=headers,
        json={
            "client_event_uuid": str(uuid.uuid4()),
            "device_id": device_id,
            "camera_channel": scenario.camera_channel,
            "detected_at": now.isoformat(),
            "confidence": scenario.confidence,
            "bbox": [220, 92, 340, 295],
            "model": "yolo11n-demo",
        },
    )
    create_resp.raise_for_status()
    event_data = create_resp.json()
    event_id = event_data["event_id"]

    last_frame_resp: dict[str, Any] = {}
    for seq in range(1, frames_count + 1):
        is_first = seq == 1
        is_final = seq == frames_count
        person_present = scenario.person_present_final if is_final else True
        captured_at = datetime.now(UTC)
        jpeg_bytes = generate_synthetic_frame(
            camera_channel=scenario.camera_channel,
            risk_tier=scenario.risk_tier,
            sequence_number=seq,
            total_frames=frames_count,
            captured_at=captured_at,
            banner_bgr=scenario.banner_bgr,
            label=scenario.label,
        )
        frame_resp = client.post(
            f"{prefix}/api/v1/events/{event_id}/frames",
            headers=headers,
            data={
                "sequence_number": str(seq),
                "captured_at": captured_at.isoformat(),
                "person_present": "true" if person_present else "false",
                "is_first": "true" if is_first else "false",
                "is_final": "true" if is_final else "false",
            },
            files={"file": (f"demo_frame_{seq}.jpg", jpeg_bytes, "image/jpeg")},
        )
        frame_resp.raise_for_status()
        last_frame_resp = frame_resp.json()

    return {
        "event_id": event_id,
        "risk_tier": scenario.risk_tier,
        "camera_channel": scenario.camera_channel,
        "frames_sent": frames_count,
        "event_status": last_frame_resp.get("event_status"),
        "ai_decision": last_frame_resp.get("ai_decision"),
    }


def run_simulation(
    client: httpx.Client,
    *,
    device_id: str,
    api_key: str,
    frames_count: int = 3,
    base_url: str = "",
    scenarios: tuple[SimulatedScenario, ...] = DEFAULT_SCENARIOS,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for scenario in scenarios:
        results.append(
            send_simulated_event(
                client,
                device_id=device_id,
                api_key=api_key,
                scenario=scenario,
                frames_count=frames_count,
                base_url=base_url,
            )
        )
    return results


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Simula eventos Edge (LOW/MEDIUM/HIGH) con imágenes JPEG sintéticas."
    )
    parser.add_argument(
        "--base-url",
        default="http://localhost:8000",
        help="URL base de central_server (default: http://localhost:8000).",
    )
    parser.add_argument(
        "--device-id",
        default="dev-mac-webcam-001",
        help="EDGE_DEVICE_ID registrado en central_server.",
    )
    parser.add_argument(
        "--api-key",
        default="dev-edge-api-key",
        help="EDGE_API_KEY asociada al dispositivo Edge.",
    )
    parser.add_argument(
        "--frames",
        type=int,
        default=3,
        help="Cantidad de frames JPEG por ráfaga simulada (default: 3).",
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    with httpx.Client(timeout=20.0) as client:
        results = run_simulation(
            client,
            base_url=args.base_url,
            device_id=args.device_id,
            api_key=args.api_key,
            frames_count=args.frames,
        )
    for item in results:
        print(
            f"[OK] event_id={item['event_id']} cam={item['camera_channel']} "
            f"tier={item['risk_tier']} frames={item['frames_sent']} "
            f"status={item['event_status']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

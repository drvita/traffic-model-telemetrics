from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import status

ALLOWED_JPEG_MIME_TYPES = {"image/jpeg", "image/jpg"}
JPEG_MAGIC_PREFIX = b"\xff\xd8\xff"


class InvalidFrameError(ValueError):
    """Error de validación al almacenar o resolver un frame JPEG."""

    def __init__(
        self, detail: str, status_code: int = status.HTTP_400_BAD_REQUEST
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def _assert_not_symlink_chain(raw_path: Path, stop_at: Path) -> None:
    """Verifica cada segmento de una ruta sin resolver antes para detectar symlinks."""
    current = raw_path
    stop_resolved = stop_at.resolve()
    while True:
        if current.is_symlink():
            raise InvalidFrameError(
                "Ruta con symlink no permitida.", status.HTTP_400_BAD_REQUEST
            )
        if current == stop_at or current.resolve() == stop_resolved:
            break
        if current.parent == current:
            break
        current = current.parent


def _resolve_base_dir(storage_dir: str | Path) -> Path:
    raw_base = Path(storage_dir)
    if raw_base.is_symlink():
        raise InvalidFrameError(
            "Directorio base de almacenamiento inválido.",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    raw_base.mkdir(parents=True, exist_ok=True)
    if raw_base.is_symlink():
        raise InvalidFrameError(
            "Directorio base de almacenamiento inválido.",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    return raw_base.resolve()


def validate_jpeg_payload(
    content_type: str | None,
    data: bytes,
    max_bytes: int,
) -> None:
    """Valida MIME, tamaño y magic bytes reales de una imagen JPEG."""
    normalized_mime = (content_type or "").split(";", 1)[0].strip().lower()
    if normalized_mime not in ALLOWED_JPEG_MIME_TYPES:
        raise InvalidFrameError(
            "Tipo de contenido inválido; se requiere image/jpeg.",
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        )
    if not data:
        raise InvalidFrameError(
            "El archivo de frame está vacío.", status.HTTP_400_BAD_REQUEST
        )
    if len(data) > max_bytes:
        raise InvalidFrameError(
            f"El frame excede el tamaño máximo permitido ({max_bytes} bytes).",
            status.HTTP_413_CONTENT_TOO_LARGE,
        )
    if not data.startswith(JPEG_MAGIC_PREFIX):
        raise InvalidFrameError(
            "El contenido binario no corresponde a un JPEG válido.",
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        )


def validate_and_save_frame_jpeg(
    storage_dir: str | Path,
    client_id: uuid.UUID,
    event_id: uuid.UUID,
    sequence_number: int,
    content_type: str | None,
    data: bytes,
    max_bytes: int,
) -> str:
    """Valida JPEG y lo guarda bajo una ruta segura generada en servidor."""
    validate_jpeg_payload(content_type=content_type, data=data, max_bytes=max_bytes)

    base_dir = _resolve_base_dir(storage_dir)
    rel_path = (
        Path(str(client_id))
        / str(event_id)
        / f"frame_{int(sequence_number):02d}_{uuid.uuid4().hex[:8]}.jpg"
    )
    raw_target = base_dir / rel_path
    _assert_not_symlink_chain(raw_target, base_dir)

    resolved_target = raw_target.resolve()
    if base_dir not in resolved_target.parents:
        raise InvalidFrameError(
            "Ruta de almacenamiento fuera de directorio permitido.",
            status.HTTP_400_BAD_REQUEST,
        )

    resolved_target.parent.mkdir(parents=True, exist_ok=True)
    _assert_not_symlink_chain(raw_target, base_dir)
    resolved_target.write_bytes(data)
    return rel_path.as_posix()


def resolve_frame_file_path(storage_dir: str | Path, storage_path: str) -> Path:
    """Resuelve de forma segura un frame almacenado impidiendo path traversal y symlinks."""
    if not storage_path:
        raise InvalidFrameError("Ruta de frame vacía.", status.HTTP_404_NOT_FOUND)
    raw = Path(storage_path)
    if raw.is_absolute() or ".." in raw.parts:
        raise InvalidFrameError("Ruta de frame inválida.", status.HTTP_400_BAD_REQUEST)

    base_dir = _resolve_base_dir(storage_dir)
    raw_target = base_dir / raw
    _assert_not_symlink_chain(raw_target, base_dir)

    resolved_target = raw_target.resolve()
    if base_dir not in resolved_target.parents:
        raise InvalidFrameError(
            "Ruta fuera del directorio de almacenamiento.", status.HTTP_400_BAD_REQUEST
        )

    if not resolved_target.is_file():
        raise InvalidFrameError(
            "Archivo de frame no encontrado en disco.", status.HTTP_404_NOT_FOUND
        )
    return resolved_target

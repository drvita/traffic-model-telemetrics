from __future__ import annotations

import hmac

from fastapi import HTTPException, Request, status

from app.core.config import get_settings


def verify_mcp_api_key(request: Request) -> None:
    """Valida API Key MCP vía X-MCP-Api-Key o Authorization: Bearer (fail-closed)."""
    settings = get_settings()
    expected = (settings.MCP_API_KEY or "").strip()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Servidor MCP deshabilitado o sin MCP_API_KEY configurada.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    provided = request.headers.get("X-MCP-Api-Key", "").strip()
    if not provided:
        auth_header = request.headers.get("Authorization", "").strip()
        if auth_header.lower().startswith("bearer "):
            provided = auth_header[7:].strip()

    if not provided or not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API Key MCP inválida o ausente.",
            headers={"WWW-Authenticate": "Bearer"},
        )

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.mcp.auth import verify_mcp_api_key
from app.mcp.tools import (
    TOOL_REGISTRY,
    MCPToolNotFoundError,
    list_tool_definitions,
)

MCP_PROTOCOL_VERSION = "2025-03-26"

router = APIRouter(prefix="/mcp", tags=["mcp"])


def _jsonrpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(
    req_id: Any, code: int, message: str, data: Any | None = None
) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


@router.post("")
async def mcp_streamable_http(
    request: Request,
    _: Annotated[None, Depends(verify_mcp_api_key)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    """Endpoint MCP Streamable HTTP (JSON-RPC 2.0) estrictamente de solo lectura."""
    cfg = get_settings()
    if not cfg.MCP_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="El servidor MCP está deshabilitado.",
        )

    try:
        payload = await request.json()
    except (ValueError, UnicodeDecodeError):
        return Response(
            content=json.dumps(_jsonrpc_error(None, -32700, "JSON inválido.")),
            media_type="application/json",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
        return Response(
            content=json.dumps(
                _jsonrpc_error(
                    payload.get("id") if isinstance(payload, dict) else None,
                    -32600,
                    "Solicitud JSON-RPC 2.0 inválida.",
                )
            ),
            media_type="application/json",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    req_id = payload.get("id")
    method = payload.get("method")
    raw_params = payload.get("params")
    params = {} if raw_params is None else raw_params

    if method == "notifications/initialized":
        return Response(status_code=status.HTTP_202_ACCEPTED)

    if method == "ping":
        body = _jsonrpc_result(req_id, {})
    elif method == "initialize":
        body = _jsonrpc_result(
            req_id,
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {
                    "name": "smart-surveillance-mcp",
                    "version": "1.0.0",
                },
            },
        )
    elif method == "tools/list":
        body = _jsonrpc_result(req_id, {"tools": list_tool_definitions()})
    elif method == "tools/call":
        if not isinstance(params, dict):
            body = _jsonrpc_error(req_id, -32602, "params debe ser un objeto JSON.")
        else:
            tool_name = params.get("name")
            raw_args = params.get("arguments")
            arguments = {} if raw_args is None else raw_args
            tool_meta = TOOL_REGISTRY.get(tool_name) if isinstance(tool_name, str) else None
            if tool_meta is None:
                body = _jsonrpc_error(
                    req_id, -32601, f"Tool MCP desconocida o no permitida: {tool_name}"
                )
            elif not isinstance(arguments, dict):
                body = _jsonrpc_error(
                    req_id, -32602, "arguments debe ser un objeto JSON."
                )
            else:
                try:
                    parsed_input = tool_meta["input_model"].model_validate(arguments)
                except ValidationError as exc:
                    safe_errors = [
                        {
                            "loc": list(err.get("loc", ())),
                            "msg": str(err.get("msg", "")),
                            "type": str(err.get("type", "")),
                        }
                        for err in exc.errors(include_url=False)
                    ]
                    body = _jsonrpc_error(
                        req_id,
                        -32602,
                        "Parámetros inválidos para la tool MCP.",
                        data=safe_errors,
                    )
                else:
                    try:
                        output_model = await tool_meta["handler"](db, parsed_input)
                        structured = output_model.model_dump(mode="json")
                        body = _jsonrpc_result(
                            req_id,
                            {
                                "content": [
                                    {
                                        "type": "text",
                                        "text": json.dumps(structured, ensure_ascii=False),
                                    }
                                ],
                                "structuredContent": structured,
                                "isError": False,
                            },
                        )
                    except (MCPToolNotFoundError, ValueError) as exc:
                        body = _jsonrpc_result(
                            req_id,
                            {
                                "content": [{"type": "text", "text": str(exc)}],
                                "isError": True,
                            },
                        )
    else:
        body = _jsonrpc_error(req_id, -32601, f"Método MCP no soportado: {method}")

    return Response(
        content=json.dumps(body, ensure_ascii=False),
        media_type="application/json",
        status_code=status.HTTP_200_OK,
    )

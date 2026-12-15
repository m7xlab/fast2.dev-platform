"""MCP server wiring: authenticated ASGI endpoint + per-app session manager."""
from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import HTTPException
from mcp.server.mcpserver import MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp
from mcp.server.transport_security import TransportSecuritySettings

from app.config import settings
from app.mcp import client
from app.mcp.tools import register_tools
from app.security.keycloak import _decode_token, bypass_enabled, mcp_call_active

logger = logging.getLogger("control_plane.mcp")

INSTRUCTIONS = (
    "fast2.dev Control Plane. Use these tools to initialise and manage dbt projects, "
    "read data-quality (f2dq) reports and alerts, search the data catalog (f2dc), and "
    "manage data streaming (CDC) pipelines. "
    "To understand a dbt project, start with get_catalog_project_brief and drill down "
    "with the other get_catalog_* tools. "
    "Every call runs with the signed-in user's own permissions. Tools whose description "
    "starts with 'CHANGES STATE' modify the platform; confirm intent with the user first."
)


def build_server(app: Any) -> MCPServer:
    client.bind_app(app)
    server = MCPServer(
        name="fast2dev-control-plane",
        title="fast2.dev Control Plane",
        instructions=INSTRUCTIONS,
        version=getattr(app, "version", "") or "",
    )
    register_tools(server)
    return server


@asynccontextmanager
async def mcp_lifespan(app: Any) -> AsyncIterator[None]:
    """Run a fresh streamable-HTTP session manager for the app's lifetime."""
    app.state.mcp_asgi = None
    if not settings.mcp_enabled:
        yield
        return
    server = build_server(app)
    server.streamable_http_app(
        streamable_http_path="/",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    async with server.session_manager.run():
        app.state.mcp_asgi = StreamableHTTPASGIApp(server.session_manager)
        try:
            yield
        finally:
            app.state.mcp_asgi = None


async def _send_json(send: Any, status_code: int, payload: dict[str, Any], headers: dict[str, str] | None = None) -> None:
    body = json.dumps(payload).encode()
    raw_headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    for key, value in (headers or {}).items():
        raw_headers.append((key.lower().encode(), value.encode()))
    await send({"type": "http.response.start", "status": status_code, "headers": raw_headers})
    await send({"type": "http.response.body", "body": body})


class McpEndpoint:
    """ASGI endpoint for ``/mcp``: rejects anything without a valid Keycloak token."""

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        if not bypass_enabled():
            token = _bearer_token(scope)
            if not token:
                await _send_json(send, 401, {"detail": "Not authenticated"}, {"WWW-Authenticate": "Bearer"})
                return
            marker = mcp_call_active.set(True)
            try:
                await _decode_token(token)
            except HTTPException as exc:
                await _send_json(
                    send, exc.status_code, {"detail": exc.detail}, {"WWW-Authenticate": "Bearer"}
                )
                return
            except Exception:  # noqa: BLE001
                logger.exception("mcp token validation failed")
                await _send_json(send, 503, {"detail": "identity provider unavailable"})
                return
            finally:
                mcp_call_active.reset(marker)
        handler = getattr(getattr(scope.get("app"), "state", None), "mcp_asgi", None)
        if handler is None:
            await _send_json(send, 503, {"detail": "MCP endpoint is not available"})
            return
        await handler(scope, receive, send)


def _bearer_token(scope: dict[str, Any]) -> str | None:
    for key, value in scope.get("headers") or []:
        if key.lower() == b"authorization":
            text = value.decode("latin-1").strip()
            if text.lower().startswith("bearer "):
                return text[7:].strip() or None
    return None

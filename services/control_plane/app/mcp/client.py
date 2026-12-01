"""In-process REST bridge used by every MCP tool.

Tools never touch services directly: they call the control plane's own REST
API through an ASGI transport carrying the caller's bearer token, so each call
runs the same dependencies (principal, group and role guards, audit) as the UI.
"""
from __future__ import annotations

import json
from typing import Any

import httpx
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError

from app.security.keycloak import mcp_call_active

MAX_CHARS = 24_000
DEFAULT_LIMIT = 50
MAX_LIMIT = 200

_app: Any = None


def bind_app(app: Any) -> None:
    global _app
    _app = app


def clamp(limit: int | None, default: int = DEFAULT_LIMIT) -> int:
    if limit is None:
        return default
    return max(1, min(int(limit), MAX_LIMIT))


def _bearer(ctx: Context) -> str | None:
    headers = ctx.headers or {}
    for key in ("authorization", "Authorization"):
        value = headers.get(key)
        if value:
            return value
    return None


def _error_detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:500]
    if isinstance(body, dict) and "detail" in body:
        detail = body["detail"]
        return detail if isinstance(detail, str) else json.dumps(detail, default=str)[:1500]
    return json.dumps(body, default=str)[:1500]


async def call_api(
    ctx: Context,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    body: Any = None,
) -> Any:
    if _app is None:
        raise ToolError("control plane MCP is not bound to the application")
    headers = {"Accept": "application/json"}
    bearer = _bearer(ctx)
    if bearer:
        headers["Authorization"] = bearer
    marker = mcp_call_active.set(True)
    try:
        transport = httpx.ASGITransport(app=_app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://control-plane.mcp") as client:
            response = await client.request(
                method,
                path,
                params={k: v for k, v in (params or {}).items() if v is not None},
                json=body,
                headers=headers,
                timeout=120.0,
            )
    finally:
        mcp_call_active.reset(marker)
    if response.status_code == 401:
        raise ToolError("not authenticated: the access token is missing, expired or invalid")
    if response.status_code == 403:
        raise ToolError(f"permission denied: {_error_detail(response)}")
    if response.status_code >= 400:
        raise ToolError(f"{method} {path} failed ({response.status_code}): {_error_detail(response)}")
    if response.status_code == 204 or not response.content:
        return {"ok": True}
    try:
        return response.json()
    except ValueError:
        return {"text": response.text[:MAX_CHARS]}


def pick(item: Any, keys: tuple[str, ...]) -> Any:
    if not isinstance(item, dict):
        return item
    return {k: item[k] for k in keys if k in item and item[k] not in (None, "", [], {})}


def matches(item: Any, search: str | None) -> bool:
    if not search:
        return True
    return search.lower() in json.dumps(item, default=str).lower()


def page(items: list[Any], limit: int, label: str = "items") -> dict[str, Any]:
    total = len(items)
    out: dict[str, Any] = {"total": total, label: items[:limit]}
    if total > limit:
        out["truncated"] = f"showing {limit} of {total}; narrow with search/filters or raise limit (max {MAX_LIMIT})"
    return out


def render(data: Any) -> str:
    text = json.dumps(data, default=str, separators=(",", ":"), ensure_ascii=False)
    if len(text) > MAX_CHARS:
        return text[:MAX_CHARS] + f'… [truncated {len(text) - MAX_CHARS} chars; use filters or a smaller limit]'
    return text

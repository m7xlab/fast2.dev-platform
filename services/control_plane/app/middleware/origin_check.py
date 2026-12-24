"""Refuse cross-site writes that ride on the console's session cookies.

A browser attaches the console cookies to a request from any page on the
same site, including embedded apps on sibling hosts. Writes authenticated
by cookie must therefore come from the console's own origin. Requests
with an ``Authorization`` header (SPA, CI, MCP) are not affected, and
requests without ``Origin``/``Referer`` are not browser cross-site
requests.
"""
from __future__ import annotations

import logging
from urllib.parse import urlsplit

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}
SESSION_COOKIES = ("f2d_access_token", "refresh_token", "session")


def _header(scope: Scope, name: bytes) -> str:
    for key, value in scope.get("headers") or []:
        if key == name:
            return value.decode("latin-1")
    return ""


def _cookies(scope: Scope) -> str:
    return "; ".join(v.decode("latin-1") for k, v in scope.get("headers") or [] if k == b"cookie")


def _origin(url: str) -> tuple[str, str]:
    try:
        parts = urlsplit(url)
    except ValueError:
        return "", ""
    return (parts.scheme or "").lower(), (parts.netloc or "").lower()


class OriginCheckMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in SAFE_METHODS or _header(scope, b"authorization"):
            await self.app(scope, receive, send)
            return
        cookie = _cookies(scope)
        if not any(f"{name}=" in cookie for name in SESSION_COOKIES):
            await self.app(scope, receive, send)
            return
        source = _header(scope, b"origin") or _header(scope, b"referer")
        if not source:
            await self.app(scope, receive, send)
            return
        own = (_header(scope, b"x-forwarded-host") or _header(scope, b"host")).split(",")[0].strip().lower()
        own_scheme = (_header(scope, b"x-forwarded-proto") or scope.get("scheme") or "").split(",")[0].strip().lower()
        scheme, host = _origin(source)
        if not own or not host or not own_scheme or host != own or scheme != own_scheme:
            logger.warning("origin check: refused %s %s from %s://%s", scope["method"], scope.get("path"), scheme, host)
            await JSONResponse({"detail": "cross-site request refused"}, status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)

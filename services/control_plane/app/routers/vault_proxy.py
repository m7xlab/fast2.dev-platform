"""Vault reverse-proxy router.

Vault runs in-cluster at ``http://vault-ui.vault.svc.cluster.local:8200``
and is **not** reachable from the public internet.

The Admin Panel embeds Vault as a same-origin iframe. Vault's UI hardcodes
``rootURL=/ui/`` and API calls to ``/v1/...``, so this router proxies:

  * ``/api/vault-proxy/{path}``  → vault ``/{path}``  (legacy prefix)
  * ``/ui/{path}``               → vault ``/ui/{path}``
  * ``/v1/{path}``               → vault ``/v1/{path}``

All three require an admin session (Bearer **or** ``f2d_access_token``
cookie) so Vault stays shielded behind the control plane.

Implementation notes
--------------------
We **buffer** the upstream body (not stream). An earlier StreamingResponse
variant closed the ``httpx.AsyncClient`` before the ASGI server finished
reading the body, which produced ``ERR_HTTP2_PROTOCOL_ERROR`` (HTTP 200
with a truncated/corrupt stream) in Chromium. Vault UI pages are small
enough to buffer; httpx also decompresses gzip for us, so we strip
``Content-Encoding`` / ``Content-Length`` before returning.
"""
from __future__ import annotations

import logging
import os

import httpx
from fastapi import APIRouter, Depends, Request, Response

from app.config import settings
from app.security.keycloak import Principal, _decode_token

logger = logging.getLogger("control_plane.vault_proxy")

router = APIRouter(tags=["vault-proxy"])

DEFAULT_VAULT_TARGET = "http://vault-ui.vault.svc.cluster.local:8200"


def _vault_target() -> str:
    return (
        os.getenv("VAULT_PROXY_TARGET")
        or os.getenv("VAULT_INTERNAL_URL")
        or settings.vault_upstream_url
        or DEFAULT_VAULT_TARGET
    ).rstrip("/")


_STRIPPED_HEADERS = frozenset(
    {
        "x-frame-options",
        "content-security-policy",
        "content-security-policy-report-only",
        # httpx decompresses the body; these must not be forwarded.
        "content-encoding",
        "content-length",
    }
)

_INJECTED_HEADERS = {
    "X-Forwarded-By": "fast2dev-control-plane",
    "X-Frame-Options": "SAMEORIGIN",
}

_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)


def _filter_upstream_request_headers(headers: httpx.Headers) -> dict[str, str]:
    """Client headers to send upstream.

    The browser's ``Accept-Encoding`` is replaced with ``gzip``: Vault 2.x answers
    ``zstd`` or ``br`` when offered, which httpx cannot decode without extra packages,
    and the body would reach the browser still compressed but without its header.
    """
    out: dict[str, str] = {}
    for k, v in headers.items():
        lk = k.lower()
        if lk in _HOP_BY_HOP or lk in ("host", "accept-encoding"):
            continue
        out[k] = v
    out["Accept-Encoding"] = "gzip"
    return out


def _filter_upstream_response_headers(headers: httpx.Headers) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in headers.items():
        lk = k.lower()
        if lk in _STRIPPED_HEADERS or lk in _HOP_BY_HOP:
            continue
        out[k] = v
    out.update(_INJECTED_HEADERS)
    return out


_ACCESS_COOKIE = "f2d_access_token"


async def _admin_from_request(request: Request) -> Principal:
    auth = request.headers.get("authorization") or request.headers.get("Authorization")
    if auth and auth.lower().startswith("bearer "):
        token = auth.split(None, 1)[1].strip()
    else:
        token = request.cookies.get(_ACCESS_COOKIE)
    if not token:
        from fastapi import HTTPException, status

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    claims = await _decode_token(token)
    realm_roles, group_paths = _coerce_roles(claims)
    return Principal(
        sub=claims["sub"],
        username=claims.get("preferred_username") or claims.get("email", ""),
        email=claims.get("email"),
        name=claims.get("name"),
        avatar_url=None,
        realm_roles=realm_roles,
        group_paths=group_paths,
    )


def _coerce_roles(claims: dict) -> tuple[list[str], list[str]]:
    realm_roles = list(claims.get("realm_access", {}).get("roles", []))
    groups_raw = claims.get("groups", []) or []
    group_paths: list[str] = []
    for g in groups_raw:
        if isinstance(g, str):
            group_paths.append(g.lstrip("/"))
    return realm_roles, group_paths


async def _require_admin_iframe(request: Request) -> Principal:
    principal = await _admin_from_request(request)
    if not principal.is_admin:
        from fastapi import HTTPException, status

        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin required",
        )
    return principal


async def _proxy(request: Request, vault_path: str) -> Response:
    """Forward ``request`` to in-cluster Vault at ``/{vault_path}``."""
    target_base = _vault_target()
    path = vault_path.lstrip("/")
    url = f"{target_base}/{path}" if path else target_base + "/"
    if request.url.query:
        url = f"{url}?{request.url.query}"

    body = await request.body()
    upstream_headers = _filter_upstream_request_headers(request.headers)
    upstream_headers["Content-Length"] = str(len(body))
    # So Vault (and OIDC redirect logic) sees the public control-plane URL,
    # not the in-cluster service hostname.
    upstream_headers["X-Forwarded-Proto"] = request.headers.get("x-forwarded-proto", "https")
    upstream_headers["X-Forwarded-Host"] = request.headers.get(
        "x-forwarded-host", request.headers.get("host", "data.fast2.dev")
    )
    upstream_headers["X-Forwarded-Port"] = request.headers.get("x-forwarded-port", "443")
    upstream_headers["X-Forwarded-For"] = request.headers.get(
        "x-forwarded-for", request.client.host if request.client else ""
    )

    client_timeout = httpx.Timeout(connect=10.0, read=60.0, write=60.0, pool=10.0)
    logger.info("vault-proxy: %s %s -> %s", request.method, request.url.path, url)

    async with httpx.AsyncClient(timeout=client_timeout, follow_redirects=False) as client:
        upstream_resp = await client.request(
            method=request.method,
            url=url,
            headers=upstream_headers,
            content=body if body else None,
        )
        # Read body while the client is still open (fixes HTTP/2 PROTOCOL_ERROR).
        content = upstream_resp.content
        status_code = upstream_resp.status_code
        response_headers = _filter_upstream_response_headers(upstream_resp.headers)

    return Response(
        content=content,
        status_code=status_code,
        headers=response_headers,
    )


_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]


@router.api_route("/api/vault-proxy", methods=_METHODS, include_in_schema=False)
@router.api_route("/api/vault-proxy/", methods=_METHODS, include_in_schema=False)
async def proxy_api_root(
    request: Request,
    _admin: Principal = Depends(_require_admin_iframe),
) -> Response:
    return await _proxy(request, "")


@router.api_route("/api/vault-proxy/{path:path}", methods=_METHODS, include_in_schema=False)
async def proxy_api_subpath(
    request: Request,
    path: str,
    _admin: Principal = Depends(_require_admin_iframe),
) -> Response:
    return await _proxy(request, path)


@router.api_route("/ui", methods=_METHODS, include_in_schema=False)
@router.api_route("/ui/", methods=_METHODS, include_in_schema=False)
async def proxy_ui_root(
    request: Request,
    _admin: Principal = Depends(_require_admin_iframe),
) -> Response:
    return await _proxy(request, "ui/")


@router.api_route("/ui/{path:path}", methods=_METHODS, include_in_schema=False)
async def proxy_ui_subpath(
    request: Request,
    path: str,
    _admin: Principal = Depends(_require_admin_iframe),
) -> Response:
    return await _proxy(request, f"ui/{path}")


@router.api_route("/v1/{path:path}", methods=_METHODS, include_in_schema=False)
async def proxy_v1_subpath(
    request: Request,
    path: str,
    _admin: Principal = Depends(_require_admin_iframe),
) -> Response:
    return await _proxy(request, f"v1/{path}")

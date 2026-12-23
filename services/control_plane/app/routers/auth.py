"""OIDC auth router.

Uses Keycloak's standard authorization-code flow with a confidential
client (client_id + client_secret). Pattern mirrors the removed legacy
User Console Flask app: a single
``/api/auth/login`` endpoint that 302s to Keycloak, and a single
``/oidc/callback`` endpoint that exchanges the code for tokens, sets
them as cookies, and 302s back to the SPA.

No PKCE — the confidential client keeps things simple and matches what
already works in production for the legacy User Console.
"""
from __future__ import annotations

import hmac
import logging
from urllib.parse import urlsplit
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from app.config import settings
from app.deps import current_user
from app.models.user import User
from app.security.keycloak import Principal, get_current_principal

logger = logging.getLogger("control_plane.auth")

router = APIRouter(tags=["auth"])


# ----- Schemas ----------------------------------------------------------------


class MeResponse(BaseModel):
    principal: Principal
    user: dict[str, Any]
    # RBAC summary so the SPA can do its own group-filter on
    # every nav render without re-deriving from the principal. Empty
    # fields are still emitted so legacy callers don't break.
    is_admin: bool = False
    normalized_groups: list[str] = []
    nav_map: dict[str, list[str]] = {}
    # Capability role for f2dq/f2dc gating: "administrators" |
    # "users" | "viewers" (see ``Principal.app_role``). The SPA hides
    # Run/Remove/Edit-schedule controls from the lower roles — the
    # server enforces the same matrix independently.
    app_role: str = "viewers"


class TokenResponse(BaseModel):
    access_token: str
    expires_in: int
    refresh_token: str | None = None


# ----- Helpers ----------------------------------------------------------------


def _client_id() -> str:
    return settings.keycloak_client_id


def _client_secret() -> str | None:
    """Client secret for the confidential flow. Read from settings."""
    secret = settings.keycloak_client_secret
    return secret.get_secret_value() if secret else None


def _callback_uri(request: Request) -> str:
    """The redirect URI registered with Keycloak.

    The legacy client ``user-console-fast2dev-data-platform`` has
    ``https://data.fast2.dev/oidc/callback`` in its ``redirectUris``.
    We use the same path so we can reuse the working client without
    having to register a new one.
    """
    return f"{settings.public_base_url}/oidc/callback"


def _set_auth_cookies(response: Response, access_token: str, expires_in: int, refresh_token: str | None,
                      id_token: str | None = None) -> None:
    """Set the access/refresh cookies on the response.

    Both cookies are now ``HttpOnly``. The SPA keeps an
    in-memory copy of the access token (see ``frontend/src/lib/api.ts``)
    and attaches it as ``Authorization: Bearer …`` on every request. The
    cookies exist only for the server-to-server ``/oidc/callback`` /
    ``/api/auth/refresh`` round-trips and as a soft fallback for
    ``/api/auth/me`` on a cold SPA load (when the in-memory token has
    been wiped by a hard reload). ``get_current_principal`` (in
    ``app/security/keycloak.py``) reads ``request.cookies`` if the
    Authorization header is absent.
    """
    response.set_cookie(
        "f2d_access_token",
        access_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        max_age=expires_in,
        path="/",
    )
    if refresh_token:
        response.set_cookie(
            "refresh_token",
            refresh_token,
            httponly=True,
            secure=settings.cookie_secure,
            samesite=settings.cookie_samesite,
            max_age=30 * 24 * 3600,
            path="/",
        )
    if id_token:
        response.set_cookie(
            "f2d_id_token",
            id_token,
            httponly=True,
            secure=settings.cookie_secure,
            samesite=settings.cookie_samesite,
            max_age=30 * 24 * 3600,
            path="/api/auth/logout",
        )


# ----- Login: redirect to Keycloak -------------------------------------------


def safe_next(value: str | None) -> str:
    if not value or not value.startswith("/") or value.startswith("//") or value.startswith("/\\"):
        return "/"
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or any(c in value for c in "\r\n\t"):
        return "/"
    return value


@router.get("/api/auth/login", summary="Redirect to Keycloak")
async def login(request: Request, next: str | None = None) -> RedirectResponse:
    """302-redirect the browser to Keycloak's authorization endpoint.

    We build the URL using the standard authorization-code flow
    parameters. ``state`` is a random nonce stored in a short-lived
    cookie so we can validate it on the callback.
    """
    import secrets

    state = secrets.token_urlsafe(24)
    # Use a 10-minute cookie so the state survives the user bouncing
    # through Keycloak's login form, but expires shortly after.
    request.cookies  # touch to avoid lint
    redirect = RedirectResponse(
        url=(
            f"{settings.keycloak_issuer}/protocol/openid-connect/auth"
            f"?response_type=code"
            f"&client_id={_client_id()}"
            f"&redirect_uri={_callback_uri(request)}"
            f"&scope=openid+profile+email+groups"
            f"&state={state}"
        ),
        status_code=302,
    )
    redirect.set_cookie(
        "f2d_oauth_state",
        state,
        httponly=True,
        secure=True,
        samesite="lax",
        max_age=600,
        path="/",
    )
    # Remember where the user wanted to go before login.
    if next:
        redirect.set_cookie(
            "f2d_next",
            safe_next(next),
            httponly=True,
            secure=True,
            samesite="lax",
            max_age=600,
            path="/",
        )
    return redirect


# ----- Callback: exchange code for tokens ------------------------------------


@router.get("/oidc/callback", summary="Keycloak redirect target")
async def callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
) -> RedirectResponse:
    """Keycloak redirects the browser here after authentication.

    Exchange the authorization code for tokens using the confidential
    client's secret, then set the tokens as cookies and 302 back to
    the SPA root.
    """
    if not code:
        raise HTTPException(status_code=400, detail="missing code")
    if not state:
        raise HTTPException(status_code=400, detail="missing state")

    expected = request.cookies.get("f2d_oauth_state")
    if not expected or not hmac.compare_digest(state.encode(), expected.encode()):
        raise HTTPException(status_code=400, detail="state mismatch")

    next_path = safe_next(request.cookies.get("f2d_next"))
    secret = _client_secret()
    if not secret:
        logger.error("keycloak_client_secret not configured; cannot exchange code")
        raise HTTPException(status_code=500, detail="client secret not configured")

    token_url = f"{settings.keycloak_issuer}/protocol/openid-connect/token"
    redirect_uri = _callback_uri(request)
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.post(
            token_url,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": _client_id(),
                "client_secret": secret,
            },
        )
        if r.status_code >= 400:
            logger.error("keycloak token exchange failed: status=%s body=%s", r.status_code, r.text)
            raise HTTPException(status_code=502, detail=f"keycloak exchange failed: {r.text}")
        payload = r.json()

    access_token = payload["access_token"]
    # Keycloak's default access-token TTL is 5 minutes, which
    # makes the HttpOnly ``f2d_access_token`` cookie (used by the Admin
    # Panel's Vault iframe and as a soft fallback for /api/auth/me) expire
    # mid-session and silently break the iframes. We pad the cookie's
    # Max-Age to a longer 8h window so the cookies stay valid for the
    # length of a typical working day; the JWT's own ``exp`` claim is
    # still respected by ``_decode_token`` on the server side, so
    # short-lived tokens are still verified correctly when the cookie
    # is sent.
    jwt_expires_in = int(payload.get("expires_in", 300))
    cookie_expires_in = max(jwt_expires_in, 8 * 3600)
    refresh_token = payload.get("refresh_token")

    # Redirect back to the SPA. The SPA's AuthBootstrap reads the
    # cookie and lifts it into its in-memory token store.
    redirect = RedirectResponse(url=next_path, status_code=302)
    _set_auth_cookies(redirect, access_token, cookie_expires_in, refresh_token, payload.get("id_token"))
    # Clear one-shot cookies.
    redirect.delete_cookie("f2d_oauth_state")
    redirect.delete_cookie("f2d_next")
    return redirect


# ----- /api/auth/me ----------------------------------------------------------


# Canonical RBAC map exposed to the SPA. Mirrors
# ``app/routers/nav.py:NAV_ROUTES`` + the IFRAMES list's
# ``required_groups`` so the frontend doesn't have to re-implement the
# group-matching logic in two places. Empty list = visible to all
# authenticated users. ``admin_panel`` is always admin-only.
NAV_MAP: dict[str, list[str]] = {
    # --- SPA routes (sidebar) ---
    "home": [],
    "admin_panel": [],  # visibility = is_admin (enforced separately)
    "dbt_init": ["Data Platform Services/Data_Project_Initialization"],
    "dbt_manage": ["Data Platform Services/Data_Project_Management"],
    "stats": ["Data Platform Services/Data_Platform_Stats"],
    "f2dq": ["Data Platform Services/Data_Quality"],
    "f2dc": ["Data Platform Services/Data_Catalog"],
    "data_replication": ["Data Platform Services/Data_Replication"],
    "data_modeling": ["Data Platform Services/Data_Manipulation"],
    "data_orchestration": ["Data Platform Services/Data_Orchestration"],
    "data_governance": ["Data Platform Services/Data_Governance"],
    "data_analysis": ["Data Platform Services/Data_Analysis"],
    "platform_monitoring": ["Data Platform Services/Platform_Monitoring"],
    "platform_storage": ["Data Platform Services/Data_Platform"],
    "platform_workflows": ["Data Platform Services/Data_Platform"],
    "data_repository": ["Data Platform Services/Data_Platform"],
    "bigquery": ["Data Platform Services/Data_Platform_Stats"],
    "google_cloud": ["Data Platform Services/Data_Platform"],
    "profile": [],
    "configuration": [],
    # --- Vault iframe (admin-only) ---
    "vault": [],  # visibility = is_admin
}


@router.get("/api/auth/me", response_model=MeResponse, summary="Current principal + user row")
async def me(
    principal: Principal = Depends(get_current_principal),
    user: User = Depends(current_user),
) -> MeResponse:
    return MeResponse(
        principal=principal,
        user={
            "id": user.id,
            "email": user.email,
            "preferred_username": user.preferred_username,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "avatar_url": user.avatar_url,
            # SPA uses this to decide whether to render the
            # Keycloak gravatar URL (``avatar_url``) or trust the proxy URL
            # (``/api/profile/avatar/{id}``) that points at the BYTEA bytes.
            "has_avatar_data": user.avatar_data is not None,
            "preferences": user.preferences or {},
            "created_at": user.created_at.isoformat() if user.created_at else None,
            "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
        },
        is_admin=bool(principal.is_admin),
        normalized_groups=principal.normalized_groups,
        nav_map=NAV_MAP,
        app_role=principal.app_role,
    )


@router.get("/api/auth/whoami", summary="Current principal summary (RBAC bits)")
async def whoami(
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    """Cheap RBAC summary endpoint for the SPA sidebar filter.

    The SPA calls this (no /me join) on every navigation so the
    sidebar filter can use ``principal.has_group`` directly without
    re-fetching the full /me payload. Returns:

    * ``is_admin``           — boolean
    * ``normalized_groups``  — list[str], lowercased, no leading slash
    * ``nav_map``            — dict[nav_key → required_groups]
    * ``app_role``           — "administrators" | "users" | "viewers"
    """
    return {
        "is_admin": bool(principal.is_admin),
        "normalized_groups": principal.normalized_groups,
        "group_paths": list(principal.group_paths or []),
        "realm_roles": list(principal.realm_roles or []),
        "app_role": principal.app_role,
        "nav_map": NAV_MAP,
    }


# ----- /api/auth/refresh -----------------------------------------------------


@router.post("/api/auth/refresh", response_model=TokenResponse)
async def refresh(request: Request) -> TokenResponse:
    refresh_token = request.cookies.get("refresh_token")
    if not refresh_token:
        raise HTTPException(status_code=401, detail="no refresh cookie")

    secret = _client_secret()
    if not secret:
        raise HTTPException(status_code=500, detail="client secret not configured")

    token_url = f"{settings.keycloak_issuer}/protocol/openid-connect/token"
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.post(
            token_url,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": _client_id(),
                "client_secret": secret,
            },
        )
        if r.status_code >= 400:
            logger.warning("refresh failed: status=%s body=%s", r.status_code, r.text)
            raise HTTPException(status_code=401, detail="refresh failed")
        payload = r.json()

    access_token = payload["access_token"]
    # Same cookie-Max-Age padding as the /oidc/callback path
    # so refreshed cookies last the length of a working day instead of
    # 5 minutes. The JWT ``exp`` claim is still enforced server-side by
    # ``_decode_token``.
    jwt_expires_in = int(payload.get("expires_in", 300))
    cookie_expires_in = max(jwt_expires_in, 8 * 3600)
    new_refresh = payload.get("refresh_token", refresh_token)

    # NB: the JSON response carries the JWT's *real* ``expires_in`` so the
    # SPA's proactive refresh timer fires before the JWT actually expires.
    # The cookie itself uses ``cookie_expires_in`` (8 h) so iframe auth
    # doesn't break mid-session; the cookie's contents are rotated each
    # refresh, so the long Max-Age only matters when the user leaves the
    # SPA idle.
    response = JSONResponse(
        TokenResponse(
            access_token=access_token,
            expires_in=jwt_expires_in,
            refresh_token=new_refresh,
        ).model_dump()
    )
    _set_auth_cookies(response, access_token, cookie_expires_in, new_refresh, payload.get("id_token"))
    return response


# ----- /api/auth/logout ------------------------------------------------------


@router.post("/api/auth/logout")
async def logout(request: Request) -> JSONResponse:
    """Clear the console cookies and hand the SPA Keycloak's end-session URL.

    The browser must visit that URL itself: Keycloak then loads every client's
    front-channel logout URL so each embedded service drops its own session.
    Revoking the session server-side first would leave Keycloak nothing to
    fan the logout out from.
    """
    from urllib.parse import urlencode

    params = {"client_id": _client_id(), "post_logout_redirect_uri": f"{settings.public_base_url}/login"}
    id_token = request.cookies.get("f2d_id_token")
    if id_token:
        params["id_token_hint"] = id_token
    response = JSONResponse(
        {"logout_url": f"{settings.keycloak_issuer}/protocol/openid-connect/logout?{urlencode(params)}"}
    )
    response.delete_cookie("refresh_token")
    response.delete_cookie("f2d_access_token")
    response.delete_cookie("f2d_id_token", path="/api/auth/logout")
    return response

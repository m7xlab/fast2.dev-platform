"""Keycloak OIDC + RBAC.

Maps the removed legacy User Console flask-oidc + custom RBAC pattern to Authlib +
FastAPI dependency-injection.

The required Keycloak vars are validated at startup via ``app.config.Settings``;
if any are missing, the app fails to boot (per §1 "MUST" constraint).

Dev auth bypass
---------------
Set ``DISABLE_AUTH_FOR_DEV=true`` and ``APP_ENV`` not equal to ``"production"``
to bypass Keycloak entirely. Every ``Depends(get_current_principal)`` and
``Depends(current_user)`` will return a synthetic admin Principal/User, so
the SPA and the API can be exercised end-to-end without SSO. The flag is
**refused** in production deployments and a startup WARNING is logged
loudly every time the process boots.
"""
from __future__ import annotations

import logging
import os
from contextvars import ContextVar
from typing import Iterable, Optional

import httpx
from authlib.jose import JsonWebKey, jwt
from authlib.jose.errors import JoseError
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2AuthorizationCodeBearer
from pydantic import BaseModel

from app.config import settings

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# DISABLE_AUTH_FOR_DEV bypass
# ---------------------------------------------------------------------------

_BYPASS_SUB = "dev-bypass"
_BYPASS_USERNAME = "dev-admin"
_BYPASS_EMAIL = "dev@local"
_BYPASS_NAME = "Dev Admin (auth bypass)"
# All known platform groups, so RBAC checks pass everywhere. Mirror the
# constants in app/security/rbac_map.py — keep in sync if you add groups.
_BYPASS_REALM_ROLES = ["Admin", "admin", "offline_access"]
_BYPASS_GROUPS = [
    "data-platform-services/admins",
    "data-platform-services/users",
    "Data Platform Services/Data_Replication",
    "Data Platform Services/Data_Streaming",
    "Data Platform Services/Data_Manipulation",
    "Data Platform Services/Data_Orchestration",
    "Data Platform Services/Data_Quality",
    "Data Platform Services/Data_Catalog",
    "Data Platform Services/Data_Platform",
    "Data Platform Services/Data_Platform_Stats",
    "Data Platform Services/Data_Project_Initialization",
    "Data Platform Services/Data_Project_Management",
]


def bypass_enabled() -> bool:
    """True iff ``DISABLE_AUTH_FOR_DEV=true`` AND we are not in production.

    Exposed so the SPA's ``/api/configuration`` endpoint can echo it back
    to the client and the AppShell can render the "SSO disabled" banner.
    """
    if os.getenv("DISABLE_AUTH_FOR_DEV", "").strip().lower() not in (
        "1", "true", "yes", "on", "y", "t"
    ):
        return False
    app_env = (
        os.getenv("APP_ENV", "").strip().lower()
        or os.getenv("ENV", "").strip().lower()
    )
    if app_env == "production":
        # Loud refusal — never allow bypass in prod.
        logger.critical(
            "DISABLE_AUTH_FOR_DEV is TRUE but APP_ENV=production — IGNORING. "
            "This is a configuration error. Remove one of the two flags."
        )
        return False
    return True


def _synthetic_principal() -> "Principal":
    return Principal(
        sub=_BYPASS_SUB,
        username=_BYPASS_USERNAME,
        email=_BYPASS_EMAIL,
        name=_BYPASS_NAME,
        avatar_url=None,
        realm_roles=list(_BYPASS_REALM_ROLES),
        group_paths=list(_BYPASS_GROUPS),
    )


# Emit one warning per process at import time so ops sees it on every restart.
if bypass_enabled():
    logger.warning("=" * 72)
    logger.warning(
        "DEV AUTH BYPASS ACTIVE — DISABLE_AUTH_FOR_DEV=true, APP_ENV=%s",
        os.getenv("APP_ENV") or os.getenv("ENV") or "(unset)",
    )
    logger.warning(
        "All /api/* routes will return a synthetic admin principal without "
        "checking Keycloak. Do NOT enable this in production."
    )
    logger.warning("=" * 72)


class Principal(BaseModel):
    """The authenticated user extracted from the JWT.

    Equivalent of the legacy User Console ``current_user``.
    """

    sub: str
    username: str
    email: str | None = None
    name: str | None = None
    avatar_url: str | None = None
    realm_roles: list[str] = []
    group_paths: list[str] = []

    @property
    def normalized_groups(self) -> list[str]:
        """Group paths normalised to ``no leading slash, lowercased``.

        Keycloak sometimes emits paths with a leading ``/`` and the
        casing on ``Data_Platform`` / ``Data Platform`` differs between
        realms. The /api/auth/me response ships this list so the SPA
        can use it for client-side nav filtering without re-doing the
        normalisation per nav item.
        """
        return [g.strip("/").lower() for g in (self.group_paths or [])]

    @property
    def is_admin(self) -> bool:
        # RBAC. Match ``Admin`` (settings.keycloak_admin_group,
        # typically ``Admin``) AND ``Administrators`` (the realm's
        # operational admin group) — both are treated as platform
        # admins. Realm roles use lowercase ``admin`` per Keycloak's
        # ``admin`` standard role convention.
        admin_group = settings.keycloak_admin_group.strip("/").lower()
        aliases = {"admin", "administrators"}
        for r in self.realm_roles or []:
            if r.strip("/").lower() in aliases:
                return True
        for g in self.group_paths or []:
            tail = g.strip("/").lower()
            if tail.endswith("/" + admin_group) or tail == admin_group:
                return True
            # also match the ``Access Management/Administrators``
            # style alias directly.
            last = tail.rsplit("/", 1)[-1]
            if last in aliases:
                return True
        return False

    @property
    def app_role(self) -> str:
        """Canonical app role for *capability* gating inside a feature:
        ``"administrators"``, ``"users"`` or ``"viewers"``.

        Derived from the Keycloak identity the realm template defines
        (``platform/charts/infra_services_charts/idp_sso_manager/
        realm_teamplate.json``), which pairs the three Access Management
        groups with three realm roles:

        * ``Access Management/Administrators`` → realm roles
          ``consoleAdmin`` + ``Admin``      → ``"administrators"``
        * ``Access Management/Users``        → realm roles ``User`` +
          ``readwrite``                     → ``"users"``
        * ``Access Management/Viewers``      → realm role ``Viewer``
                                               → ``"viewers"``

        Precedence: platform admin (``is_admin``) wins, then the
        ``consoleAdmin`` realm role (the realm hands it out together
        with ``Admin`` on ``Access Management/Administrators``;
        ``is_admin`` itself only matches ``admin`` / ``administrators``,
        so we accept it here without widening platform-wide admin
        semantics), then the realm roles ``User`` / ``Viewer``
        (case-insensitive), then the group tails ``users`` /
        ``viewers``. A principal matching none of these falls back to
        ``"viewers"`` — least privilege, and equal to the pre-RBAC
        behaviour where only admins could run anything.

        NOTE: ``app_role`` only decides *capabilities* (run now /
        delete / edit schedule). Feature visibility stays governed by
        the ``Data Platform Services/Data_Quality`` and
        ``.../Data_Catalog`` group gates, which every role passes as
        long as Keycloak has granted it (per product requirement all
        three roles get both features).
        """
        if self.is_admin:
            return "administrators"
        roles = {r.strip().lower() for r in (self.realm_roles or [])}
        if "consoleadmin" in roles:
            return "administrators"
        if "user" in roles:
            return "users"
        if "viewer" in roles:
            return "viewers"
        for g in self.group_paths or []:
            tail = g.strip("/").lower().rsplit("/", 1)[-1]
            if tail == "users":
                return "users"
            if tail == "viewers":
                return "viewers"
        return "viewers"

    def has_group(self, group_path: str) -> bool:
        """Case-insensitive ``endswith`` match against the principal's
        normalised groups. Returns True for admins regardless of group
        membership so the admin user can always see every iframe /
        sidebar entry (mirrors the legacy ``app.py`` behaviour)."""
        if self.is_admin:
            return True
        needle = group_path.strip("/").lower()
        for g in self.normalized_groups:
            if g == needle or g.endswith("/" + needle):
                return True
        return False

    @property
    def in_data_platform_group(self) -> bool:
        return any(
            g == settings.keycloak_data_platform_group
            or g.endswith(f"/{settings.keycloak_data_platform_group}")
            for g in self.group_paths
        )


oauth2_scheme = OAuth2AuthorizationCodeBearer(
    authorizationUrl=f"{settings.keycloak_issuer}/protocol/openid-connect/auth",
    tokenUrl=f"{settings.keycloak_issuer}/protocol/openid-connect/token",
    scopes={
        "openid": "OpenID Connect",
        "profile": "Profile",
        "email": "Email",
    },
    # When the dev bypass is active, anonymous requests must reach
    # ``get_current_principal`` so it can short-circuit with a synthetic
    # admin. We let the FastAPI dep return ``None`` instead of raising 401,
    # then the bypass path takes over.
    auto_error=False,
)


_jwks_cache: dict | None = None


async def _load_jwks() -> dict:
    global _jwks_cache
    if _jwks_cache is not None:
        return _jwks_cache
    async with httpx.AsyncClient(timeout=5.0) as client:
        r = await client.get(settings.keycloak_jwks_url)
        r.raise_for_status()
        _jwks_cache = r.json()
    return _jwks_cache


# True while an MCP tool is calling the REST API in-process on behalf of the
# hub's caller; widens the accepted audiences to ``settings.mcp_audiences``.
mcp_call_active: ContextVar[bool] = ContextVar("mcp_call_active", default=False)


def _accepted_audiences() -> list[str]:
    audiences = [settings.keycloak_audience]
    if mcp_call_active.get():
        audiences.extend(a for a in settings.mcp_audiences if a not in audiences)
    return audiences


async def _decode_token(token: str, check_audience: bool = True) -> dict:
    jwks = await _load_jwks()
    key = JsonWebKey.import_key_set(jwks)
    options = {
        "iss": {"essential": True, "value": settings.keycloak_issuer},
        "exp": {"essential": True},
    }
    if check_audience:
        options["aud"] = {"essential": False, "values": _accepted_audiences()}
    try:
        claims = jwt.decode(token, key, claims_options=options)
        claims.validate()
        return dict(claims)
    except JoseError as exc:
        logger.warning("JWT validation failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def _coerce_roles(claims: dict) -> tuple[list[str], list[str]]:
    realm_roles = list(claims.get("realm_access", {}).get("roles", []))
    groups_raw: Iterable[str] = claims.get("groups", []) or []
    group_paths: list[str] = []
    for g in groups_raw:
        if isinstance(g, str):
            group_paths.append(g.lstrip("/"))
    return realm_roles, group_paths


async def get_current_principal(
    request: Request,
    token: Optional[str] = Depends(oauth2_scheme),
) -> Principal:
    # Short-circuit when the operator has explicitly disabled auth
    # for a non-production environment. Synthetic admin, no JWT decode.
    if bypass_enabled():
        principal = _synthetic_principal()
        request.state.principal = principal
        return principal

    # ``f2d_access_token`` is now HttpOnly, so the SPA
    # can't read it via ``document.cookie``. The primary auth path is
    # ``Authorization: Bearer …`` (set from the SPA's in-memory token
    # store). When the header is absent we fall back to the cookie so a
    # cold SPA reload — after the in-memory token has been wiped — can
    # still hit ``/api/auth/me`` once before the SPA triggers a
    # ``/api/auth/refresh`` to repopulate its store. The refresh cookie
    # is also HttpOnly; the browser attaches it automatically when
    # ``credentials: "include"`` is set.
    if not token:
        cookie_token = request.cookies.get("f2d_access_token")
        if cookie_token:
            token = cookie_token

    # No token and bypass is off → behave like before (401).
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    claims = await _decode_token(token)
    realm_roles, group_paths = _coerce_roles(claims)
    principal = Principal(
        sub=claims["sub"],
        username=claims.get("preferred_username") or claims.get("email", ""),
        email=claims.get("email"),
        name=claims.get("name"),
        avatar_url=_avatar_from_claims(claims),
        realm_roles=realm_roles,
        group_paths=group_paths,
    )
    request.state.principal = principal
    from app.services.presence import mark_seen

    await mark_seen(principal.sub)
    return principal


def _avatar_from_claims(claims: dict) -> str | None:
    picture = claims.get("picture")
    if picture:
        return picture
    email = claims.get("email")
    if not email:
        return None
    import hashlib

    digest = hashlib.md5(email.strip().lower().encode("utf-8")).hexdigest()
    return f"https://www.gravatar.com/avatar/{digest}?d=identicon"


def require_admin(principal: Principal = Depends(get_current_principal)) -> Principal:
    if not principal.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin required")
    return principal


def require_data_platform(
    principal: Principal = Depends(get_current_principal),
) -> Principal:
    if not (principal.is_admin or principal.in_data_platform_group):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Data Platform group membership required",
        )
    return principal


async def require_ci_client(
    request: Request,
    token: Optional[str] = Depends(oauth2_scheme),
) -> dict:
    """Accept only a client-credentials JWT from ``settings.ci_oidc_client_id``.

    Used by the Argo ``console-sync`` step. Dev auth bypass is honoured so
    local tests can hit ``/api/ci`` without Keycloak.
    """
    if bypass_enabled():
        return {"azp": "dev-bypass", "sub": _BYPASS_SUB}

    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Client-credentials tokens carry the CI client's own audience, not the
    # console's; the azp check below is what binds the token to the CI client.
    claims = await _decode_token(token, check_audience=False)
    azp = str(claims.get("azp") or claims.get("client_id") or "")
    expected = settings.ci_oidc_client_id
    if azp != expected:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CI client credentials required",
        )
    request.state.ci_claims = claims
    return claims

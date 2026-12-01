"""Configuration router — exposes non-secret runtime settings to the SPA.

Mirrors the legacy ``/api/config`` endpoint that the User Console used to
read theme, customer name, and feature flags. Returns ONLY safe values
(no secrets, no internal hostnames).

Auth is OPTIONAL: AuthBootstrap calls this before the SPA knows whether a
session exists. Requiring a JWT here caused 401 → login bounce races after
SSO (especially on /f2dq and /f2dc). When a valid Bearer is present we still
echo principal summary; anonymous callers get the public app/flags only.
"""
from __future__ import annotations

import os
from typing import Any, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import settings
from app.security.keycloak import (
    Principal,
    _avatar_from_claims,
    _coerce_roles,
    _decode_token,
    _synthetic_principal,
    bypass_enabled,
)

router = APIRouter(prefix="/api/configuration", tags=["configuration"])

_optional_bearer = HTTPBearer(auto_error=False)


def _truthy(name: str, default: str = "1") -> bool:
    """Parse an env var as a boolean. Accepts 0/1, true/false, yes/no."""
    raw = os.getenv(name, default).strip().lower()
    return raw in ("1", "true", "yes", "on", "y", "t")


async def _optional_principal(
    request: Request,
    creds: Optional[HTTPAuthorizationCredentials] = Depends(_optional_bearer),
) -> Principal | None:
    """Best-effort principal for config — never raises 401."""
    if bypass_enabled():
        return _synthetic_principal()
    token = creds.credentials if creds else None
    if not token:
        return None
    try:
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
        return principal
    except Exception:  # noqa: BLE001 — treat invalid/expired as anonymous
        return None


@router.get("")
async def get_config(
    principal: Principal | None = Depends(_optional_principal),
) -> dict[str, Any]:
    """Return the public runtime configuration for the SPA.

    All values here are safe to ship to the browser — no secrets, no
    internal cluster hostnames. The SPA uses these to drive theme,
    customer copy, and feature flags.
    """
    if principal is None:
        principal_block: dict[str, Any] = {
            "is_admin": False,
            "groups": [],
            "roles": [],
        }
    else:
        principal_block = {
            "is_admin": bool(principal.is_admin),
            "groups": [g.strip("/") for g in (principal.group_paths or [])],
            "roles": list(principal.realm_roles or []),
        }
    return {
        "app": {
            "env": settings.app_env,
            "customer": settings.customer,
            "version": "0.1.0",
            "public_base_url": settings.public_base_url,
            # True when DISABLE_AUTH_FOR_DEV is on AND APP_ENV is
            # not production. The SPA uses this to render the "SSO
            # disabled" banner and skip the /login redirect.
            "auth_bypass": bypass_enabled(),
        },
        "themes": [
            "mist",
            "paper",
            "slate",
            "bone",
            "sand",
            "ink",
            "charcoal",
            "midnight",
            "forest",
            "deep",
        ],
        "flags": {
            "enable_dbt_init": _truthy("FLAG_ENABLE_DBT_INIT"),
            "enable_stats_bq_audit": _truthy("FLAG_ENABLE_STATS_BQ_AUDIT"),
            "enable_quality": _truthy("FLAG_ENABLE_QUALITY"),
            "enable_catalog": _truthy("FLAG_ENABLE_CATALOG"),
        },
        "principal": principal_block,
    }

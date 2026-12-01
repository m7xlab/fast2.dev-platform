"""Profile router — returns the current authenticated user's profile info.

Originally modelled on the removed legacy User Console ``GET /api/system_user``.

Accepts the following preference keys (validated against a small
allow-list so a buggy / hostile client can't write arbitrary JSONB blobs):

  - ``theme_preference``: ``light`` | ``dark`` | ``system``
  - ``tone``: one of the brandbook tone names (mist / paper / slate /
    bone / sand / ink / charcoal / midnight / forest / deep). Any
    3–24 char lowercase string is accepted so a future tone addition
    doesn't require a code deploy.
  - ``theme``: legacy alias for ``theme_preference`` (older field,
    still honoured for backwards-compat with clients that haven't
    migrated yet).
  - ``avatar_url``: stored on the ``User.avatar_url`` column directly.
"""
from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_db
from app.deps import current_user
from app.models.user import User
from app.security.keycloak import Principal, get_current_principal
from app.services import mcp_hub

router = APIRouter(prefix="/api/profile", tags=["profile"])

# Explicit allow-list for the theme_preference field. Other
# arbitrary keys are still accepted via the legacy ``merged_prefs.update()``
# path below; this is just the validation surface for the typed enum.
_VALID_THEME_PREFERENCES = {"light", "dark", "system"}
# 3–24 lowercase letters — covers the 10 brandbook tones plus headroom
# for future ones (e.g. "dusk", "ocean", "neon"). Anything outside this
# range is silently dropped to keep the JSONB column tidy.
_TONE_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{2,23}$")


def _coerce_theme_pref(raw: Any) -> str | None:
    """Return the canonical theme_preference value or None if invalid."""
    if not isinstance(raw, str):
        return None
    v = raw.strip().lower()
    return v if v in _VALID_THEME_PREFERENCES else None


def _coerce_tone(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    v = raw.strip().lower()
    return v if _TONE_PATTERN.match(v) else None


@router.get("")
async def get_profile(user: User = Depends(current_user)) -> dict[str, Any]:
    """Return profile information for the currently signed-in user."""
    prefs = dict(user.preferences or {})
    # Surface the typed preference explicitly in the top-level
    # payload (not just inside ``preferences``) so a freshly-shipped SPA
    # doesn't have to crack open the JSONB blob to render the UI.
    theme_pref = _coerce_theme_pref(prefs.get("theme_preference"))
    tone = _coerce_tone(prefs.get("tone"))
    return {
        "id": user.id,
        "keycloak_sub": user.keycloak_sub,
        "email": user.email,
        "username": user.preferred_username,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "avatar_url": user.avatar_url,
        "groups": [],
        "roles": [],
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
        "preferences": prefs,
        "theme_preference": theme_pref,
        "tone": tone,
    }


@router.patch("")
async def update_preferences(
    payload: dict[str, Any],
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Update the user's local preferences (theme, favourites, etc.).

    For real users (Keycloak-authenticated) we merge into the JSONB
    ``User.preferences`` column. For the dev-bypass synthetic user
    (id=-1, never persisted to the DB) we write to the on-disk JSON
    store at ``/tmp/control-plane/dev_user_prefs.json`` so the SPA's
    theme + avatar_url actually survive page reloads.

    Typed validation for ``theme_preference`` and ``tone``.
    Invalid values are silently dropped (we never want a 422 here:
    a stale SPA shouldn't break the whole PATCH for a typo'd field).
    """
    payload = dict(payload or {})

    # Normalise the theme_preference field. Accept the legacy ``theme``
    # alias as a fallback for clients that haven't migrated.
    if "theme_preference" in payload:
        coerced = _coerce_theme_pref(payload["theme_preference"])
        if coerced is None:
            payload.pop("theme_preference", None)
        else:
            payload["theme_preference"] = coerced
    elif "theme" in payload:
        coerced = _coerce_theme_pref(payload["theme"])
        if coerced is not None:
            payload["theme_preference"] = coerced
            # Keep the legacy field too so any old client reading from
            # ``preferences.theme`` still sees its value.
            payload["theme"] = coerced

    if "tone" in payload:
        coerced_tone = _coerce_tone(payload["tone"])
        if coerced_tone is None:
            payload.pop("tone", None)
        else:
            payload["tone"] = coerced_tone

    merged_prefs = dict(user.preferences or {})
    merged_prefs.update(payload)

    name_fields: dict[str, Any] = {}
    for k in ("first_name", "last_name"):
        if k in payload:
            name_fields[k] = payload[k]

    if user.id == -1 and (user.keycloak_sub or "").startswith("dev-"):
        # Dev-bypass synthetic user — write to disk.
        from app.security.dependencies import persist_dev_user_preferences

        full = dict(merged_prefs)
        if user.avatar_url is not None:
            full["avatar_url"] = user.avatar_url
        if "avatar_url" in payload:
            full["avatar_url"] = payload["avatar_url"]
        full.update(name_fields)
        persist_dev_user_preferences(full)
        return {
            "status": "ok",
            "preferences": merged_prefs,
            "theme_preference": _coerce_theme_pref(merged_prefs.get("theme_preference")),
            "tone": _coerce_tone(merged_prefs.get("tone")),
        }

    # Real (Keycloak-authenticated) user — JSONB column. ``user`` was loaded by
    # ``current_user`` in this request's own session (``get_db`` is resolved once
    # per request), so the row is updated there. A second session here would
    # wait on the first one's row lock.
    user.preferences = merged_prefs
    if "avatar_url" in payload:
        user.avatar_url = payload["avatar_url"]
    for k, v in name_fields.items():
        setattr(user, k, v)
    db.add(user)
    await db.commit()
    return {
        "status": "ok",
        "preferences": merged_prefs,
        "theme_preference": _coerce_theme_pref(merged_prefs.get("theme_preference")),
        "tone": _coerce_tone(merged_prefs.get("tone")),
    }


def _request_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.cookies.get("f2d_access_token", "")


@router.get("/mcp-hub")
async def get_mcp_hub(
    request: Request,
    refresh: bool = False,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    """MCP hub readiness for the signed-in user plus connect instructions.

    The per-service status is checked live against the hub with the caller's
    own access token, so it reflects exactly what their AI client will get.
    """
    hub_url = settings.mcp_hub_url.strip()
    status = await mcp_hub.hub_status(
        _request_token(request), principal.sub, list(principal.realm_roles or []), refresh=refresh
    )
    return {
        "enabled": mcp_hub.hub_enabled(),
        "name": mcp_hub.HUB_NAME,
        "url": hub_url,
        "status": status,
        "clients": mcp_hub.connect_clients(hub_url) if hub_url else [],
        "workspace": {"path": "/data-modeling"},
        "git": mcp_hub.git_providers(settings.git_provider, settings.data_model_repo_url),
    }

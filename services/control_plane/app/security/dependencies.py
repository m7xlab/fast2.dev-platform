"""User-aware auth dependencies (Stage 2).

Maps the removed legacy User Console Flask login + RBAC pattern
to FastAPI dependency-injection style.

The functions exported here are intentionally side-effect-free; they
either return a ``Principal`` or raise HTTP 401/403.

Dev auth bypass
---------------
When ``DISABLE_AUTH_FOR_DEV=true`` and ``APP_ENV != production``,
``current_user`` skips Keycloak entirely and returns a synthetic admin
``User`` row (created in-memory, no DB hit). Same bypass pattern as
``get_current_principal`` in ``app/security/keycloak.py``.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.models.user import User
from app.security.keycloak import (
    Principal,
    bypass_enabled,
    get_current_principal,
    require_admin,
    require_data_platform,
)

logger = logging.getLogger("control_plane.dependencies")

LAST_SEEN_INTERVAL = timedelta(minutes=5)


async def _current_user_impl(
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Resolve the JWT principal to a ``User`` row, creating it on first login.

    Equivalent of the legacy User Console ``handle_user_login``.
    """
    res = await db.execute(select(User).where(User.keycloak_sub == principal.sub))
    user = res.scalar_one_or_none()
    if user is None:
        user = User(
            keycloak_sub=principal.sub,
            email=principal.email or "",
            preferred_username=principal.username,
            first_name=(principal.name or "").split(" ", 1)[0] or None,
            last_name=(principal.name or "").split(" ", 1)[1] if (principal.name and " " in principal.name) else None,
            avatar_url=principal.avatar_url,
            preferences={},
            last_login_at=datetime.now(timezone.utc),
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        return user

    # ``last_login_at`` is a coarse "last seen" stamp. Writing it on every
    # request took a row lock that the request session held until the handler
    # finished, so any second writer of the same row in that request waited on
    # it forever and every later request queued behind. It is now refreshed at
    # most once per ``LAST_SEEN_INTERVAL`` and committed immediately, so the
    # lock is released before the handler runs.
    now = datetime.now(timezone.utc)
    last = user.last_login_at
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    if last is None or now - last >= LAST_SEEN_INTERVAL:
        user.last_login_at = now
        await db.commit()
        await db.refresh(user)
    return user


_DEV_PREFS_PATH: Optional[Path] = None
_DEV_PREFS_LOCK = threading.RLock()


def _resolve_dev_prefs_path() -> Path:
    global _DEV_PREFS_PATH
    if _DEV_PREFS_PATH is None:
        _DEV_PREFS_PATH = Path(
            os.getenv(
                "DEV_USER_PREFS_PATH",
                "/tmp/control-plane/dev_user_prefs.json",
            )
        )
        _DEV_PREFS_PATH.parent.mkdir(parents=True, exist_ok=True)
    return _DEV_PREFS_PATH


def _load_dev_preferences() -> dict[str, Any]:
    """Read the synthetic dev user's persisted preferences from disk.

    Returns an empty dict when the file is missing or unreadable. The
    shape mirrors the ``users.preferences`` JSONB column for real users
    plus ``first_name`` / ``last_name`` / ``avatar_url`` so the SPA's
    Profile → Preferences tab actually sticks across page reloads.
    """
    path = _resolve_dev_prefs_path()
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))  # type: ignore[no-any-return]
    except Exception:  # noqa: BLE001
        logger.exception("dev_user_prefs.json unreadable; using defaults")
        return {}


def _persist_dev_preferences(payload: dict[str, Any]) -> None:
    """Atomically write the dev user's preferences JSON to disk."""
    import tempfile

    path = _resolve_dev_prefs_path()
    with _DEV_PREFS_LOCK:
        fd, tmp = tempfile.mkstemp(
            prefix="devprefs.", suffix=".json", dir=str(path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, sort_keys=True)
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            raise


def _synthetic_dev_user() -> User:
    """In-memory synthetic admin for the dev auth bypass.

    Avoids hitting the database so this path works even if migrations
    haven't run on a brand-new environment. ``id`` is a sentinel negative
    value so it can never collide with a real PK.

    Preferences / avatar_url are persisted to a small JSON file on disk so
    the SPA's PATCH /api/profile (theme, avatar URL) actually sticks
    across page reloads in dev mode. Without this, every request would
    spawn a fresh User with ``preferences={}`` and the user would see
    their theme choice vanish on the next refresh.
    """
    persisted = _load_dev_preferences()
    avatar_url = persisted.get("avatar_url")
    prefs = {k: v for k, v in persisted.items() if k not in {"avatar_url", "first_name", "last_name"}}
    return User(
        id=-1,
        keycloak_sub="dev-bypass",
        email="dev@local",
        preferred_username="dev-admin",
        first_name=persisted.get("first_name", "Dev"),
        last_name=persisted.get("last_name", "Admin"),
        avatar_url=avatar_url,
        preferences=prefs,
        created_at=datetime.now(timezone.utc),
        last_login_at=datetime.now(timezone.utc),
    )


def persist_dev_user_preferences(payload: dict[str, Any]) -> None:
    """Persist the synthetic dev user's preferences to disk.

    Called by ``app/routers/profile.py`` after a successful PATCH so the
    SPA's theme + avatar URL survive page reloads in dev mode. This is
    the dev-bypass analogue of the JSONB ``users.preferences`` column for
    real users.
    """
    _persist_dev_preferences(payload)


async def current_user(
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Public dependency: returns the real ``User`` row, or the synthetic
    admin if the dev bypass is active.
    """
    if bypass_enabled() and principal.sub == "dev-bypass":
        return _synthetic_dev_user()
    return await _current_user_impl(principal=principal, db=db)


def require_role(*roles: str):
    """Factory: 403 unless principal has at least one of the realm roles."""
    allowed = set(roles)

    def _dep(principal: Principal = Depends(get_current_principal)) -> Principal:
        if principal.is_admin:
            return principal
        if not (set(principal.realm_roles) & allowed):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"role required: {sorted(allowed)}",
            )
        return principal

    return _dep


def require_can_run(
    principal: Principal = Depends(get_current_principal),
) -> Principal:
    """403 unless the principal may trigger a regeneration ("Run now").

    f2dq / f2dc capability matrix (derived from ``Principal.app_role``,
    which maps the Keycloak Access Management groups + realm roles):

        Administrators  run ✅  delete ✅  edit schedule ✅
        Users           run ✅  delete ❌  edit schedule ❌
        Viewers         run ❌  delete ❌  edit schedule ❌

    Read endpoints stay on ``require_group(...)`` (all three roles);
    delete + schedule edit stay on ``require_admin``.
    """
    if principal.app_role not in ("administrators", "users"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="run requires the Administrators or Users role",
        )
    return principal


def require_can_edit(
    principal: Principal = Depends(get_current_principal),
) -> Principal:
    """403 unless the principal may edit dbt project configuration files.

    dbt Project Management matrix (product decision — mirrors the
    f2dq/f2dc ``require_can_run`` gate):

        Administrators  edit ✅  publish ✅  rename ✅
        Users           edit ✅  publish ✅  rename ✅
        Viewers         read only

    Reads stay on ``require_group(DATA_PROJECT_MGMT_GROUP)``; every
    mutation carries BOTH dependencies so a Viewer in the group keeps
    read access but cannot stage, publish or rename anything.
    """
    if principal.app_role not in ("administrators", "users"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="editing requires the Administrators or Users role",
        )
    return principal


def require_group(*group_paths: str):
    """Factory: 403 unless principal is in any of the listed Keycloak groups."""
    allowed = {p.strip("/") for p in group_paths}

    def _dep(principal: Principal = Depends(get_current_principal)) -> Principal:
        if principal.is_admin:
            return principal
        if not any(p in allowed for p in principal.group_paths):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"group required: {sorted(allowed)}",
            )
        return principal

    return _dep


def require_group_with_role(groups: Iterable[str], roles: Iterable[str]):
    """Mirrors ``app.py:657-692`` — must be in *group* OR have *role* (Admin-style)."""
    groups_set = {g.strip("/") for g in groups}
    roles_set = set(roles)

    def _dep(principal: Principal = Depends(get_current_principal)) -> Principal:
        in_group = any(p in groups_set for p in principal.group_paths)
        has_role = principal.is_admin or bool(set(principal.realm_roles) & roles_set)
        if not (in_group or has_role):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="data-platform group or Admin role required",
            )
        return principal

    return _dep


__all__ = [
    "current_user",
    "require_role",
    "require_can_run",
    "require_can_edit",
    "require_group",
    "require_group_with_role",
    "require_admin",
    "require_data_platform",
]

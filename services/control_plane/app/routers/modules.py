"""Module registry router for the Administrator Panel.

Exposes the module enable/disable controls persisted in the
``control_plane.modules`` and ``control_plane.module_overrides`` tables.

Endpoints
---------

* ``GET /api/modules`` — effective module list for the *current* user.
  Every row is returned with an ``enabled`` flag derived from
  ``default_enabled`` plus any matching role/group override. The SPA
  sidebar hides items where ``enabled`` is false (including for
  admins), so the Modules admin toggles are immediately visible in
  the left nav.

* ``GET /api/modules/all`` — admin-only listing of every module with
  the raw ``default_enabled`` flag and overrides. Backs the Admin
  panel's Modules tab.

* ``PATCH /api/modules/{key}`` — admin-only: set the module's
  ``default_enabled`` flag.

* ``POST /api/modules/{key}/override`` — admin-only: upsert a
  per-role / per-group override.

* ``DELETE /api/modules/{key}/override`` — admin-only: drop every
  override for the module (reset to defaults). Optionally accepts a
  ``?role_or_group=X`` query string to drop a single override.

The effective list is what the SPA sidebar consumes on every render via
``/api/insights/specs`` (which now merges both ``IFRAMES`` and custom
``iframe_sites``). Caching is per-user, key ``modules:{groups_hash}``
with a short TTL because (a) modules are small and (b) the operator
expects toggles to take effect within seconds.
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_db
from app.models.modules import Module, ModuleOverride
from app.security.keycloak import Principal, get_current_principal, require_admin
from app.services.stats.cache import cached, invalidate_prefix
from app.services.stats.finops_client import finops_available
from app.services.stats.motherduck import motherduck_stats_available
from app.services.streaming import streaming_available

logger = logging.getLogger("control_plane.modules")
router = APIRouter(prefix="/api/modules", tags=["modules"])


# ---------------------------------------------------------------------------
# Effective list — what the SPA sidebar consumes.
# ---------------------------------------------------------------------------


def _module_payload(m: Module, *, enabled: bool, override_active: bool) -> dict[str, Any]:
    """Serialise a Module row + its effective-enable status."""
    return {
        "key": m.key,
        "label": m.label,
        "section": m.section,
        "icon": m.icon,
        "sort_order": m.sort_order,
        "default_enabled": bool(m.default_enabled),
        "enabled": bool(enabled),
        "has_override": bool(override_active),
        "description": m.description,
        "path": m.path,
        "kind": m.kind,
    }


def _resolve_groups(principal: Principal) -> set[str]:
    """Roles + group paths (without leading slash), as the effective
    list cares about realm roles AND group memberships."""
    groups: set[str] = set()
    for r in principal.realm_roles or []:
        groups.add(r)
    for g in principal.group_paths or []:
        groups.add(g.strip("/"))
    return groups


async def _load_overrides(db: AsyncSession) -> dict[str, dict[str, bool]]:
    """Return ``{module_key: {role_or_group: enabled, ...}, ...}``.

    One SQL query (cheaper than per-module SELECTs). The dict is small
    (a handful of module_keys with a handful of overrides each) so we
    just ship it back and let the SPA index by key.
    """
    res = await db.execute(select(ModuleOverride))
    overrides: dict[str, dict[str, bool]] = {}
    for row in res.scalars().all():
        overrides.setdefault(row.module_key, {})[row.role_or_group] = bool(row.enabled)
    return overrides


def _platform_available(key: str) -> bool:
    """False when the platform service behind a module is not installed."""
    if key == "stats":
        return finops_available() or motherduck_stats_available()
    if key in {"streaming", "streaming-init"}:
        return streaming_available()
    if key == "analysis":
        return settings.analysis_enabled
    return True


def _resolve_enabled(
    *,
    default_enabled: bool,
    mod_overrides: dict[str, bool],
    user_groups: set[str],
) -> tuple[bool, bool]:
    """Resolve effective enablement for one module + one user.

    Returns ``(enabled, override_active)``. A matching role/group
    override replaces ``default_enabled``; otherwise the default wins.
    Admins are deliberately *not* short-circuited to ``True`` — the
    Modules admin page writes ``default_enabled``, and the sidebar must
    hide/show the matching nav entry for every user (including the
    admin who flipped the toggle).
    """
    user_match_key = next(
        (k for k in mod_overrides.keys() if k in user_groups),
        None,
    )
    if user_match_key is not None:
        return bool(mod_overrides[user_match_key]), True
    return bool(default_enabled), False


async def _effective_modules(
    db: AsyncSession,
    principal: Principal,
) -> list[dict[str, Any]]:
    """Return the *effective* module list for the current user."""
    modules_res = await db.execute(select(Module).order_by(Module.section, Module.sort_order))
    modules = modules_res.scalars().all()
    overrides = await _load_overrides(db)
    user_groups = _resolve_groups(principal)

    out: list[dict[str, Any]] = []
    for m in modules:
        enabled, override_active = _resolve_enabled(
            default_enabled=bool(m.default_enabled),
            mod_overrides=overrides.get(m.key, {}),
            user_groups=user_groups,
        )
        if not _platform_available(m.key):
            enabled = False
        out.append(_module_payload(m, enabled=enabled, override_active=override_active))
    return out


@router.get("")
async def list_modules_for_current_user(
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Effective module list for the SPA sidebar.

    Cached per-user for 60 seconds. Admin toggles invalidate the
    ``modules:`` prefix; the next request rebuilds.
    """
    # Key by groups only — enablement no longer short-circuits for
    # admins, so two admins with different group overrides must not
    # share a single ``modules:admin`` cache entry.
    groups = sorted(_resolve_groups(principal))
    cache_key = f"modules:{','.join(groups) or '_none_'}"

    async def _produce() -> dict[str, Any]:
        items = await _effective_modules(db, principal)
        return {"items": items}

    return await cached(cache_key, ttl=60, producer=_produce)


@router.get("/all")
async def list_all_modules(
    db: AsyncSession = Depends(get_db),
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Admin-only: every module + its overrides.

    The Admin panel uses this to render the Modules tab — it shows the
    raw ``default_enabled`` value plus any existing overrides so the
    operator can flip / drop them.
    """
    mods_res = await db.execute(select(Module).order_by(Module.section, Module.sort_order))
    mods = mods_res.scalars().all()
    overrides = await _load_overrides(db)

    items = []
    for m in mods:
        items.append({
            **_module_payload(m, enabled=bool(m.default_enabled), override_active=False),
            "overrides": [
                {"role_or_group": k, "enabled": v}
                for k, v in (overrides.get(m.key) or {}).items()
            ],
        })
    return {"items": items}


@router.patch("/{key}")
async def patch_module(
    key: str,
    payload: dict[str, Any],
    db: AsyncSession = Depends(get_db),
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Admin-only: flip a single module's ``default_enabled`` flag.

    Accepts ``{"default_enabled": bool}``. Any other keys are
    silently ignored to keep the request ergonomic.
    """
    if not isinstance(payload, dict) or "default_enabled" not in payload:
        raise HTTPException(status_code=400, detail="default_enabled required")
    new_default = bool(payload["default_enabled"])
    mod = await db.get(Module, key)
    if mod is None:
        raise HTTPException(status_code=404, detail=f"unknown module {key!r}")
    mod.default_enabled = new_default
    await db.commit()
    await db.refresh(mod)
    await invalidate_prefix("modules:")
    logger.info("module %s default_enabled=%s", key, new_default)
    return _module_payload(mod, enabled=new_default, override_active=False)


@router.post("/{key}/override")
async def upsert_override(
    key: str,
    payload: dict[str, Any],
    db: AsyncSession = Depends(get_db),
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Admin-only: set a per-role / per-group override.

    Body: ``{"role_or_group": "Admin", "enabled": false}``. If an
    override row already exists for ``(key, role_or_group)`` it is
    UPDATEd in place.
    """
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="body must be object")
    target = payload.get("role_or_group")
    enabled = payload.get("enabled")
    if not isinstance(target, str) or not target.strip():
        raise HTTPException(status_code=400, detail="role_or_group required")
    if not isinstance(enabled, bool):
        raise HTTPException(status_code=400, detail="enabled (bool) required")

    mod = await db.get(Module, key)
    if mod is None:
        raise HTTPException(status_code=404, detail=f"unknown module {key!r}")
    target = target.strip()

    res = await db.execute(
        select(ModuleOverride).where(
            ModuleOverride.module_key == key,
            ModuleOverride.role_or_group == target,
        )
    )
    existing = res.scalar_one_or_none()
    if existing is None:
        existing = ModuleOverride(module_key=key, role_or_group=target, enabled=enabled)
        db.add(existing)
    else:
        existing.enabled = enabled
    await db.commit()
    await invalidate_prefix("modules:")
    logger.info("module %s override %s=%s", key, target, enabled)
    return {"module_key": key, "role_or_group": target, "enabled": enabled}


@router.delete("/{key}/override")
async def delete_override(
    key: str,
    role_or_group: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Admin-only: drop override(s) for a module.

    Without ``?role_or_group=`` ALL overrides for the module are
    deleted. With ``?role_or_group=X`` only the matching row is
    deleted. Returns ``{"deleted": n}``.
    """
    mod = await db.get(Module, key)
    if mod is None:
        raise HTTPException(status_code=404, detail=f"unknown module {key!r}")
    q = select(ModuleOverride).where(ModuleOverride.module_key == key)
    if role_or_group:
        q = q.where(ModuleOverride.role_or_group == role_or_group)
    res = await db.execute(q)
    rows = res.scalars().all()
    for r in rows:
        await db.delete(r)
    await db.commit()
    await invalidate_prefix("modules:")
    return {"module_key": key, "deleted": len(rows)}


@router.post("/invalidate")
async def invalidate_module_cache(
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Admin-only: drop every cached effective-module response.

    Cheap (clears just the prefix); the next request rebuilds.
    """
    n = await invalidate_prefix("modules:")
    return {"status": "ok", "invalidated": n}

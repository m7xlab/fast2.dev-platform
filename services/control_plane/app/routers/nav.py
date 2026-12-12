"""Nav router.

Returns the nav tree the current user can see, computed server-side.

Combines:
  - Static route group (`NAV_ROUTES` below) — drives non-iframe routes.
  - The existing ``IFRAMES`` list — drives iframe-mounted platforms.
  - Admin-managed feature flags (`app/routers/admin.py`) — hide globally
    disabled modules.
  - The user's Keycloak groups — hide routes whose ``group_required``
    doesn't intersect with ``principal.group_paths``.

Home is always visible. Admin panel is always admin-only. The result is
serialised to the shape expected by ``frontend/src/stores/nav.ts``.

Feature flags come from the Postgres-backed ``admin.py:_get_snap``
(with a 5 s in-process cache).
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.routers.admin import _get_snap as _get_admin_flags
from app.security.keycloak import Principal, get_current_principal
from app.services.stats.finops_client import finops_available
from app.services.stats.motherduck import motherduck_stats_available
from app.services.streaming import streaming_available

router = APIRouter(prefix="/api/nav", tags=["nav"])

# ---------------------------------------------------------------------------
# Static non-iframe routes
# ---------------------------------------------------------------------------
#
# Each entry:
#   to              — URL path
#   label           — display label (sidebar + search)
#   hint            — secondary line under the label
#   icon            — lucide icon name (SPA maps to component)
#   group           — sidebar group label (Workspace / Platform / …)
#   visible         — "always" | "admin_only" | "group_required"
#   group_required  — path fragment that must appear in
#                     principal.group_paths (when visible=group_required)
#   feature_flag    — admin flag key that must be truthy
#                     (in `app.routers.admin.DEFAULT_FLAGS`)

NAV_ROUTES: list[dict[str, Any]] = [
    {
        "to": "/",
        "label": "Home",
        "hint": "Platform overview",
        "icon": "LayoutDashboard",
        "group": "Workspace",
        "visible": "always",
    },
    {
        "to": "/admin",
        "label": "Administrator panel",
        "hint": "Modules · dbt ops · Vault / Keycloak",
        "icon": "ShieldCheck",
        "group": "Workspace",
        "visible": "admin_only",
        "feature_flag": "enable_admin_panel",
    },
    {
        "to": "/dbt/init",
        "label": "Data Project Initialization",
        "hint": "Scaffold a new dbt project",
        "icon": "Sparkles",
        "group": "Platform",
        "visible": "group_required",
        "group_required": "/Data_Project_Initialization",
        "feature_flag": "enable_dbt_init",
    },
    {
        "to": "/dbt/manage",
        "label": "Data Project Management",
        "hint": "Existing dbt projects",
        "icon": "Workflow",
        "group": "Platform",
        "visible": "group_required",
        "group_required": "/Data_Project_Management",
        "feature_flag": "enable_dbt_init",
    },
    {
        "to": "/stats",
        "label": "Warehouse Stats",
        "hint": "Storage, queries & spend",
        "icon": "BarChart3",
        "group": "Platform",
        "visible": "group_required",
        "group_required": "/Data_Platform_Stats",
        "feature_flag": "enable_stats_bq_audit",
        "requires": "warehouse_stats",
    },
    {
        "to": "/data-streaming/init",
        "label": "Data Streaming Initialization",
        "hint": "Stream database changes into the warehouse",
        "icon": "Waves",
        "group": "Platform",
        "visible": "group_required",
        "group_required": "/Data_Streaming",
        "requires": "streaming",
    },
    {
        "to": "/profile",
        "label": "Profile",
        "hint": "Identity & preferences",
        "icon": "User",
        "group": "Workspace",
        "visible": "always",
    },
    {
        "to": "/configuration",
        "label": "Account settings",
        "hint": "Theme & Keycloak",
        "icon": "Settings",
        "group": "Workspace",
        "visible": "always",
    },
]

# Map sidebar route → admin flag key for the Insights + Operations groups
_INSIGHTS_FLAG_MAP = {
    "/data-replication": "enable_airflow",  # Airbyte runner
    "/data-modeling":    "enable_dbt_ide",
    "/data-orchestration": "enable_airflow",
    "/data-quality":     "enable_quality",
    "/data-catalog":     "enable_catalog",
    "/data-governance":  "enable_catalog",
    "/data-analysis":    "enable_lightdash",
}
_OPS_FLAG_MAP = {
    "/data-platform-monitoring": "enable_airflow",  # grafana
    "/data-platform-storage":    "enable_minio",
    "/data-platform-workflows":  "enable_airflow",
}


def _group_required_satisfied(principal: Principal, group_required: str) -> bool:
    """Return True when the principal's groups intersect with the required key."""
    needle = group_required.strip("/")
    for g in principal.group_paths or []:
        if g.strip("/").endswith(needle) or g.strip("/").endswith(f"/{needle}"):
            return True
    return False


def _route_visible(route: dict[str, Any], principal: Principal, flags: dict[str, bool]) -> bool:
    if route.get("requires") == "warehouse_stats" and not (finops_available() or motherduck_stats_available()):
        return False
    if route.get("requires") == "streaming" and not streaming_available():
        return False
    vis = route.get("visible", "always")
    if vis == "always":
        return True
    if vis == "admin_only":
        return bool(principal.is_admin)
    if vis == "group_required":
        # group match is mandatory
        if not _group_required_satisfied(principal, route["group_required"]):
            # admin bypass: an admin sees everything
            if principal.is_admin:
                return True
            return False
    # flag gate (only applies when explicitly set)
    flag = route.get("feature_flag")
    if flag and not flags.get(flag, True):
        return False
    return True


def _static_route(route: dict[str, Any], flags: dict[str, bool]) -> dict[str, Any]:
    """Strip server-only fields; keep what the SPA needs."""
    return {
        "to": route["to"],
        "label": route["label"],
        "hint": route.get("hint"),
        "icon": route.get("icon"),
        "group": route.get("group"),
        "kind": "route",
        "feature_flag": route.get("feature_flag"),
    }


def _iframe_route(spec: dict[str, Any], flags: dict[str, bool]) -> dict[str, Any] | None:
    """Filter one iframe spec to what the SPA can render."""
    p = spec["path"]
    flag_key = (
        _INSIGHTS_FLAG_MAP.get(p)
        or _OPS_FLAG_MAP.get(p)
    )
    if flag_key and not flags.get(flag_key, True):
        return None
    return {
        "to": p,
        "label": spec.get("title") or spec.get("key") or p,
        "hint": spec.get("hint"),
        "icon": spec.get("icon"),
        "group": spec.get("group", "External"),
        "kind": "iframe",
        "external": bool(spec.get("external")),
        "iframe_base_url": spec.get("base_url"),
    }


@router.get("")
async def get_nav(
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Filtered nav tree for the current user."""
    flags_snap = await _get_admin_flags(db)
    flags = flags_snap["flags"]

    items: list[dict[str, Any]] = []
    for r in NAV_ROUTES:
        if _route_visible(r, principal, flags):
            items.append(_static_route(r, flags))

    # Pull iframe specs without importing the module (avoids a startup cycle
    # where the iframes router imports Home etc.). The IFRAMES list is the
    # public export of `app.routers.iframes`.
    try:
        from app.routers.iframes import IFRAMES  # type: ignore

        for spec_model in IFRAMES:
            spec = spec_model.model_dump()
            # External items (vault, gcp, etc.) — visible to all
            # Group-restricted items — group match + admin bypass
            grp = (spec.get("group") or "").strip("/")
            is_admin_only = (spec.get("group") or "").lower() in {"admin", "vault"}
            if grp and not is_admin_only and grp not in {"external"}:
                if not _group_required_satisfied(principal, grp) and not principal.is_admin:
                    continue
            node = _iframe_route(spec, flags)
            if node is not None:
                items.append(node)
    except Exception:  # noqa: BLE001
        # If iframes module ever moves, fall back to static items only.
        pass

    # Sort: stable order — Workspace, Platform, Insights, Operations, External
    order = {"Workspace": 0, "Platform": 1, "Insights": 2, "Operations": 3, "External": 4}
    items.sort(key=lambda it: (order.get(it.get("group") or "", 9), it["label"]))

    return {
        "items": items,
        "principal": {
            "is_admin": bool(principal.is_admin),
            "groups": [g.strip("/") for g in (principal.group_paths or [])],
        },
    }
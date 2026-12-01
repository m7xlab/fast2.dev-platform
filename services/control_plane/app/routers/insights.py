"""Insights sidebar spec router.

Merges the built-in ``IFRAMES`` registry (from ``app/routers/iframes.py``)
with admin-curated ``IframeSite`` rows from the database. The SPA sidebar
consumes ``GET /api/insights/specs`` and renders a single unified list,
sorting by ``section`` + ``sort_order``.

Custom sites honour ``iframe_sites.section`` (a ``nav_sections.key``).
When the target section's ``link_mode`` is ``external``, the row is a
new-tab bookmark (``external=true``, ``path`` = the absolute URL) —
never an in-app iframe. All other sections mount at ``/i/<slug>``.

Output shape (matches ``app.routers.iframes.IframeSpec`` so the SPA
``IframePage`` can use either source transparently):

    {
      "path": "/i/grafana-play",
      "title": "Grafana Play",
      "group": "Platform",
      "section": "platform",
      "base_url": "https://play.grafana.org/",
      "hint": "Try Grafana with public demo data",
      "external": false,
      "module_key": "custom.grafana-play",
      "source": "custom",
      "order": 250,
      "icon": "LineChart"
    }
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.deps import current_user
from app.models.modules import IframeSite, NavSection
from app.models.user import User
from app.security.keycloak import Principal, get_current_principal
from app.services.stats.cache import cached, invalidate_prefix

logger = logging.getLogger("control_plane.insights")
router = APIRouter(prefix="/api/insights", tags=["insights"])


# Legacy section-based Keycloak group gate when a custom site has an
# empty ``required_groups`` list. Only the historical Insights default
# is gated this way; other sections rely on per-row RBAC (or nothing).
_SECTION_TO_GROUP = {
    "insights": "Data Platform Services/Data_Platform",
}

# Built-in fallback labels when ``nav_sections`` has not been migrated yet.
_SECTION_LABELS = {
    "workspace": "Workspace",
    "platform": "Platform",
    "insights": "Insights",
    "operations": "Operations",
    "external": "External",
}


def _slugify_module_key(slug: str) -> str:
    """Stable module_key for the modules registry to flip on/off.

    Custom iframe sites don't ship with a Module row by default — the
    admin panel can ``POST /api/modules`` to register one if they
    want it gated. Without a Module row the entry is always visible
    to authenticated users (because we treat ``module_key=None`` as
    'no gate').
    """
    return f"custom.{slug}"


def _section_meta(
    sections: dict[str, NavSection],
    section_key: str,
) -> tuple[str, str, bool]:
    """Return ``(key, label, is_external_bookmark)`` for a site section."""
    key = (section_key or "insights").strip().lower() or "insights"
    row = sections.get(key)
    if row is not None:
        label = row.label or _SECTION_LABELS.get(key, key.title())
        is_external = (row.link_mode or "iframe").lower() == "external"
        return key, label, is_external
    label = _SECTION_LABELS.get(key, key.replace("-", " ").replace("_", " ").title())
    return key, label, key == "external"


@router.get("/specs")
async def list_insights_specs(
    principal: Principal = Depends(get_current_principal),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    """Return the unified insights spec list for the current user.

    Auth comes via ``current_user`` (401 if no JWT). Admin sees every
    custom iframe site (regardless of section or enabled) plus all
    built-ins — the SPA still hides ``enabled=false`` from menu and
    Cmd+K search. Non-admin users see only enabled custom sites.

    RBAC: custom iframe sites have a per-row
    ``required_groups`` column (list of Keycloak group paths). The
    filter is unioned with the legacy section-based gate so an admin
    who picks ``required_groups=[]`` (the default) keeps the
    section-based gating behaviour.
    """
    user_groups_norm = sorted(set(principal.normalized_groups))
    is_admin = bool(principal.is_admin)
    groups_hash = "admin" if is_admin else ",".join(user_groups_norm) or "_none_"
    cache_key = f"insights:{groups_hash}"

    def _user_matches(required: list[str] | None) -> bool:
        if not required:
            return True
        for rg in required:
            needle = rg.strip("/").lower()
            if any(g == needle or g.endswith("/" + needle) for g in user_groups_norm):
                return True
        return False

    async def _produce() -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []

        sections_res = await db.execute(select(NavSection))
        sections = {r.key: r for r in sections_res.scalars().all()}

        # Built-in IFRAMES — reuse the same data the
        # ``app/routers/iframes.list_iframe_specs`` endpoint ships. We
        # can't import the route handler (it would create a cycle), so
        # we read the IFRAMES list directly and replicate the
        # admin/groups gating logic verbatim (with the new
        # ``required_groups`` field OR'd in).
        from app.routers.iframes import IFRAMES  # type: ignore
        from app.services.link_overrides import effective_url, load_link_overrides

        overrides = await load_link_overrides(db)

        for spec in IFRAMES:
            grp = (spec.group or "").strip("/")
            legacy_match = bool(grp) and grp in user_groups_norm
            required_match = _user_matches(list(spec.required_groups or []))
            if is_admin or not grp or legacy_match or required_match:
                out.append({
                    "path": spec.path,
                    "title": spec.title,
                    "group": grp,
                    "section": None,
                    "base_url": effective_url(spec, overrides),
                    "hint": spec.hint,
                    "external": bool(spec.external),
                    "module_key": None,
                    "source": "built-in",
                    "order": spec.order,
                    "icon": None,
                    "required_groups": list(spec.required_groups or []),
                    # Built-ins are always on; custom rows expose the
                    # DB flag so the SPA Cmd+K search can hide disabled
                    # sites even for admins (who still receive them for
                    # sidebar/admin preview).
                    "enabled": True,
                })

        # Custom iframe / bookmark sites from the DB.
        sites_res = await db.execute(
            select(IframeSite).order_by(IframeSite.section, IframeSite.name)
        )
        sites = sites_res.scalars().all()
        for s in sites:
            if not is_admin and not s.enabled:
                continue
            # Per-row RBAC. If ``required_groups`` is set on
            # the row the user must match at least one of them. Empty
            # list falls back to the legacy section-based gate so
            # existing rows keep working.
            row_required = list(getattr(s, "required_groups", None) or [])
            section_key, section_label, is_external = _section_meta(
                sections, s.section or "insights"
            )
            if row_required:
                if not is_admin and not _user_matches(row_required):
                    continue
            else:
                grp_required = _SECTION_TO_GROUP.get(section_key)
                if not is_admin and grp_required:
                    mp = grp_required.strip("/").lower()
                    if mp not in user_groups_norm:
                        continue
            # External section (link_mode=external): bookmark opens the
            # absolute URL in a new tab. Never route through /i/<slug>.
            if is_external:
                path = s.url
            else:
                path = f"/i/{s.slug}"
            out.append({
                "path": path,
                "title": s.name,
                "group": section_label,
                "section": section_key,
                "base_url": s.url,
                "hint": s.hint,
                "external": bool(is_external),
                "module_key": _slugify_module_key(s.slug),
                "source": "custom",
                "order": 200 + (s.id or 0),
                "icon": s.icon or "LineChart",
                "required_groups": row_required,
                "enabled": bool(s.enabled),
            })

        out.sort(key=lambda it: (it.get("order", 100), it["title"]))
        return out

    return await cached(cache_key, ttl=300, producer=_produce)


async def invalidate_insights_cache_for_everyone() -> int:
    """Drop the cached insights specs for all users (admin use)."""
    return await invalidate_prefix("insights:")

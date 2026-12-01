"""Custom iframe-site router (Administrator Panel).

CRUD endpoints for the admin-curated list of external iframe mounts.
The new entries appear in the SPA sidebar's Insights section AND on the
admin's iframe list (and back-of-house on ``/api/insights/specs``).

Endpoints
---------

* ``GET /api/iframe-sites`` — admin-only list of every row (with
  enabled + disabled). The SPA's Admin panel uses this to render the
  "Iframe Sites" tab.

* ``POST /api/iframe-sites`` — admin-only: create a new site.

* ``PATCH /api/iframe-sites/{id}`` — admin-only: update name, url,
  icon, hint, section, enabled.

* ``DELETE /api/iframe-sites/{id}`` — admin-only: hard-delete.

The ``/api/insights/specs`` endpoint (defined in ``app/routers/insights.py``)
merges the built-in IFRAMES list with these admin-curated rows so the
SPA's sidebar sees a single unified list.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.models.modules import IframeSite
from app.security.keycloak import Principal, require_admin
from app.services.stats.cache import invalidate_prefix

logger = logging.getLogger("control_plane.iframe_sites")
router = APIRouter(prefix="/api/iframe-sites", tags=["iframe-sites"])


_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")


class IframeSiteIn(BaseModel):
    slug: str = Field(..., min_length=2, max_length=64)
    name: str = Field(..., min_length=1, max_length=120)
    url: str = Field(..., min_length=4, max_length=1024)
    icon: Optional[str] = Field(default=None, max_length=64)
    hint: Optional[str] = Field(default=None, max_length=512)
    section: str = Field(default="insights", max_length=64)
    enabled: bool = True
    # RBAC. List of Keycloak group paths the user must
    # belong to (case-insensitive endswith) to see this site. Empty
    # list = visible to everyone in the section's primary group.
    required_groups: list[str] = Field(default_factory=list)


class IframeSitePatch(BaseModel):
    name: Optional[str] = Field(default=None, max_length=120)
    url: Optional[str] = Field(default=None, max_length=1024)
    icon: Optional[str] = Field(default=None, max_length=64)
    hint: Optional[str] = Field(default=None, max_length=512)
    section: Optional[str] = Field(default=None, max_length=64)
    enabled: Optional[bool] = None
    required_groups: Optional[list[str]] = Field(default=None)


def _serialise(site: IframeSite) -> dict[str, Any]:
    return {
        "id": site.id,
        "slug": site.slug,
        "name": site.name,
        "url": site.url,
        "icon": site.icon,
        "hint": site.hint,
        "section": site.section,
        "enabled": bool(site.enabled),
        "required_groups": list(site.required_groups or []),
        "created_at": site.created_at.isoformat() if site.created_at else None,
        "updated_at": site.updated_at.isoformat() if site.updated_at else None,
    }


@router.get("")
async def list_iframe_sites(
    db: AsyncSession = Depends(get_db),
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Admin-only: every custom iframe site."""
    res = await db.execute(select(IframeSite).order_by(IframeSite.section, IframeSite.name))
    rows = res.scalars().all()
    return {"items": [_serialise(r) for r in rows]}


@router.post("")
async def create_iframe_site(
    payload: IframeSiteIn,
    db: AsyncSession = Depends(get_db),
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Admin-only: register a new iframe site.

    The new site shows up on the next sidebar render (after the SPA's
    TanStack-Query cache invalidates — see the Admin panel's
    post-save handler).
    """
    if not _SLUG_RE.match(payload.slug.lower()):
        raise HTTPException(
            status_code=400,
            detail="slug must be 2-64 chars: lowercase letters, digits, _ or -",
        )
    slug = payload.slug.lower()
    res = await db.execute(select(IframeSite).where(IframeSite.slug == slug))
    if res.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail=f"slug {slug!r} already exists")

    site = IframeSite(
        slug=slug,
        name=payload.name,
        url=payload.url,
        icon=payload.icon,
        hint=payload.hint,
        section=payload.section,
        enabled=payload.enabled,
        required_groups=list(payload.required_groups or []),
    )
    db.add(site)
    await db.commit()
    await db.refresh(site)
    await invalidate_prefix("insights:")
    logger.info("iframe_sites created: %s -> %s", slug, payload.url)
    return _serialise(site)


@router.patch("/{site_id}")
async def update_iframe_site(
    site_id: int,
    payload: IframeSitePatch,
    db: AsyncSession = Depends(get_db),
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Admin-only: patch name/url/icon/hint/section/enabled."""
    site = await db.get(IframeSite, site_id)
    if site is None:
        raise HTTPException(status_code=404, detail="not found")
    update = payload.model_dump(exclude_unset=True)
    for field, value in update.items():
        setattr(site, field, value)
    await db.commit()
    await db.refresh(site)
    await invalidate_prefix("insights:")
    return _serialise(site)


@router.delete("/{site_id}")
async def delete_iframe_site(
    site_id: int,
    db: AsyncSession = Depends(get_db),
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Admin-only: hard-delete a site."""
    site = await db.get(IframeSite, site_id)
    if site is None:
        raise HTTPException(status_code=404, detail="not found")
    await db.delete(site)
    await db.commit()
    await invalidate_prefix("insights:")
    return {"id": site_id, "deleted": True}

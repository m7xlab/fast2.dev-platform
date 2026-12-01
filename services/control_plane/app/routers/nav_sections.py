"""Nav-section router — admin-curated sidebar groups for iframe placement.

Callers:
  * ``app/main.py`` — ``include_router(nav_sections_router)``
  * ``frontend/src/routes/Admin.tsx`` — section picker + create section
  * ``frontend/src/layouts/AppShell.tsx`` — ordered section labels
  * ``app/routers/insights.py`` — section key → label / link_mode

Existing ``app/routers/nav.py`` serves a different purpose (per-user
route visibility). No ``nav_sections`` router exists yet (Glob confirmed).

Persists to Postgres ``control_plane.nav_sections`` via ORM
(``NavSection``). Synthetic row example:
  key=platform, label=Platform, sort_order=20, link_mode=iframe,
  system=true, icon=Workflow, created_at=2026-09-22T00:00:00+00:00

User instruction (verbatim): "Best goal: also be able to add a new
section (not only pick from the five existing ones)." and "If sections
are currently a fixed enum in frontend + API, add a way to create a
section (name, stable key/slug, order) stored in the backend, seeded
with the existing sections so current menu does not disappear."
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
from app.models.modules import IframeSite, NavSection
from app.security.keycloak import Principal, get_current_principal, require_admin
from app.services.stats.cache import invalidate_prefix

logger = logging.getLogger("control_plane.nav_sections")
router = APIRouter(prefix="/api/nav-sections", tags=["nav-sections"])

_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
_LINK_MODES = {"iframe", "external"}


class NavSectionIn(BaseModel):
    key: str = Field(..., min_length=2, max_length=64)
    label: str = Field(..., min_length=1, max_length=120)
    sort_order: int = Field(default=100, ge=0, le=10_000)
    # Admin-created sections default to in-app iframe mounts. External
    # (new-tab bookmark) mode is reserved for the seeded External row
    # unless an operator explicitly opts in.
    link_mode: str = Field(default="iframe", max_length=16)
    icon: Optional[str] = Field(default=None, max_length=64)


class NavSectionPatch(BaseModel):
    label: Optional[str] = Field(default=None, max_length=120)
    sort_order: Optional[int] = Field(default=None, ge=0, le=10_000)
    link_mode: Optional[str] = Field(default=None, max_length=16)
    icon: Optional[str] = Field(default=None, max_length=64)


def _serialise(row: NavSection) -> dict[str, Any]:
    return {
        "key": row.key,
        "label": row.label,
        "sort_order": int(row.sort_order or 0),
        "link_mode": row.link_mode or "iframe",
        "system": bool(row.system),
        "icon": row.icon,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@router.get("")
async def list_nav_sections(
    db: AsyncSession = Depends(get_db),
    _principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    """Any authenticated user: ordered sidebar sections."""
    res = await db.execute(
        select(NavSection).order_by(NavSection.sort_order, NavSection.label)
    )
    rows = res.scalars().all()
    return {"items": [_serialise(r) for r in rows]}


@router.post("")
async def create_nav_section(
    payload: NavSectionIn,
    db: AsyncSession = Depends(get_db),
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Admin-only: create a new sidebar section."""
    if not _KEY_RE.match(payload.key.lower()):
        raise HTTPException(
            status_code=400,
            detail="key must be 2-64 chars: lowercase letters, digits, _ or -",
        )
    key = payload.key.lower()
    link_mode = (payload.link_mode or "iframe").lower()
    if link_mode not in _LINK_MODES:
        raise HTTPException(
            status_code=400,
            detail=f"link_mode must be one of {sorted(_LINK_MODES)}",
        )
    existing = await db.get(NavSection, key)
    if existing is not None:
        raise HTTPException(status_code=409, detail=f"section {key!r} already exists")

    row = NavSection(
        key=key,
        label=payload.label,
        sort_order=payload.sort_order,
        link_mode=link_mode,
        system=False,
        icon=payload.icon,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    await invalidate_prefix("insights:")
    logger.info("nav_sections created: %s (%s)", key, payload.label)
    return _serialise(row)


@router.patch("/{section_key}")
async def update_nav_section(
    section_key: str,
    payload: NavSectionPatch,
    db: AsyncSession = Depends(get_db),
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Admin-only: rename / reorder / retarget a section."""
    row = await db.get(NavSection, section_key.lower())
    if row is None:
        raise HTTPException(status_code=404, detail="not found")
    update = payload.model_dump(exclude_unset=True)
    if "link_mode" in update:
        mode = (update["link_mode"] or "").lower()
        if mode not in _LINK_MODES:
            raise HTTPException(
                status_code=400,
                detail=f"link_mode must be one of {sorted(_LINK_MODES)}",
            )
        update["link_mode"] = mode
    for field, value in update.items():
        setattr(row, field, value)
    await db.commit()
    await db.refresh(row)
    await invalidate_prefix("insights:")
    return _serialise(row)


@router.delete("/{section_key}")
async def delete_nav_section(
    section_key: str,
    db: AsyncSession = Depends(get_db),
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Admin-only: delete a non-system section (must have no iframe sites)."""
    key = section_key.lower()
    row = await db.get(NavSection, key)
    if row is None:
        raise HTTPException(status_code=404, detail="not found")
    if row.system:
        raise HTTPException(
            status_code=400,
            detail="cannot delete a built-in system section",
        )
    in_use = await db.execute(
        select(IframeSite.id).where(IframeSite.section == key).limit(1)
    )
    if in_use.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=409,
            detail="section still has iframe sites; move or delete them first",
        )
    await db.delete(row)
    await db.commit()
    await invalidate_prefix("insights:")
    return {"key": key, "deleted": True}

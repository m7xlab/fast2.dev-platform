"""Admin configuration of built-in external links.

``GET /api/external-links``       built-in external links with their deployment
                                  default, override and effective URL.
``PUT /api/external-links/{key}`` set (``{"url": "..."}``) or clear
                                  (``{"url": null}``) the override of an
                                  overridable link. The data repository link
                                  comes from the deployment and is locked.

Custom external links are ``iframe_sites`` rows in an ``external`` section,
managed through ``/api/iframe-sites``.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.models.modules import BuiltinLinkOverride
from app.security.keycloak import Principal, require_admin
from app.services.link_overrides import (
    effective_url,
    invalidate_link_caches,
    load_link_overrides,
)

logger = logging.getLogger("control_plane.external_links")
router = APIRouter(prefix="/api/external-links", tags=["external-links"])


class ExternalLinkOverrideIn(BaseModel):
    url: Optional[str] = Field(default=None, max_length=1024)


def _builtin_external_specs():
    from app.routers.iframes import IFRAMES  # type: ignore

    return [s for s in IFRAMES if s.external]


def _key(spec) -> str:
    return spec.path.strip("/")


def _serialise(spec, overrides: dict[str, str]) -> dict[str, Any]:
    return {
        "key": _key(spec),
        "path": spec.path,
        "title": spec.title,
        "hint": spec.hint,
        "default_url": spec.base_url,
        "override_url": overrides.get(spec.path) if spec.overridable else None,
        "effective_url": effective_url(spec, overrides),
        "overridable": bool(spec.overridable),
        "order": spec.order,
    }


@router.get("")
async def list_external_links(
    db: AsyncSession = Depends(get_db),
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    overrides = await load_link_overrides(db)
    items = [_serialise(s, overrides) for s in _builtin_external_specs()]
    items.sort(key=lambda i: i["order"])
    return {"items": items}


@router.put("/{key}")
async def set_external_link_override(
    key: str,
    payload: ExternalLinkOverrideIn,
    db: AsyncSession = Depends(get_db),
    admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    spec = next((s for s in _builtin_external_specs() if _key(s) == key), None)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"unknown external link: {key}")
    if not spec.overridable:
        raise HTTPException(
            status_code=403,
            detail=f"{spec.title} is set by the deployment and cannot be changed",
        )

    url = (payload.url or "").strip()
    if url and not url.startswith(("https://", "http://")):
        raise HTTPException(status_code=422, detail="url must start with https:// or http://")

    actor = getattr(admin, "email", None) or getattr(admin, "username", None)
    row = await db.get(BuiltinLinkOverride, spec.path)
    if not url:
        if row is not None:
            await db.delete(row)
    elif row is None:
        db.add(BuiltinLinkOverride(path=spec.path, url=url, updated_by=actor))
    else:
        row.url = url
        row.updated_by = actor
    await db.commit()
    await invalidate_link_caches()
    logger.info("external link %s override %s", spec.path, url or "cleared")

    overrides = await load_link_overrides(db)
    return _serialise(spec, overrides)

"""Landing page API: live tiles from Valkey and each user's own tile layout."""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.deps import current_user
from app.models.user import User
from app.security.keycloak import Principal, get_current_principal
from app.services.home import service as home_service

router = APIRouter(prefix="/api/home", tags=["home"])


class TileLayout(BaseModel):
    order: Optional[list[str]] = None
    hidden: Optional[list[str]] = None


@router.get("/tiles")
async def home_tiles(
    principal: Principal = Depends(get_current_principal),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await home_service.tiles_for(db, user, principal)


@router.put("/layout")
async def update_home_layout(
    body: TileLayout,
    principal: Principal = Depends(get_current_principal),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await home_service.save_layout(db, user, principal, body.order, body.hidden)


@router.post("/layout/reset")
async def reset_home_layout(
    principal: Principal = Depends(get_current_principal),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await home_service.reset_layout(db, user, principal)

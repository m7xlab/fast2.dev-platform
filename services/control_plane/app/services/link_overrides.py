"""Admin URL overrides for built-in external links (``builtin_link_overrides``)."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.modules import BuiltinLinkOverride
from app.services.stats.cache import invalidate_prefix


async def load_link_overrides(db: AsyncSession) -> dict[str, str]:
    res = await db.execute(select(BuiltinLinkOverride))
    return {row.path: row.url for row in res.scalars().all()}


def effective_url(spec, overrides: dict[str, str]) -> str:
    if getattr(spec, "overridable", False) and spec.path in overrides:
        return overrides[spec.path]
    return spec.base_url


async def invalidate_link_caches() -> None:
    await invalidate_prefix("iframes:")
    await invalidate_prefix("insights:")

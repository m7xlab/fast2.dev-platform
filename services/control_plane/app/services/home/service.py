"""Landing page: background tile refresher, Valkey reads and per-user layouts."""
from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.home import UserHomeLayout
from app.models.user import User
from app.security.keycloak import Principal
from app.services.home.tiles import BY_ID, DEFAULT_ORDER, TILES, Ctx, Tile
from app.services.prometheus import PrometheusClient
from app.services.stats import cache

logger = logging.getLogger("control_plane.home")

TICK_SECONDS = 10
LEADER_KEY = "home:tiles:leader"
LEADER_TTL = 30
TILE_TIMEOUT = 25
_last_run: dict[str, float] = {}
_identity = f"{socket.gethostname()}:{os.getpid()}"


def tile_key(tile_id: str) -> str:
    return f"home:tile:{tile_id}"


async def _is_leader() -> bool:
    """Only one pod refreshes tiles. Without Valkey every pod refreshes its own memory cache."""
    redis = await cache._get_redis()
    if redis is None:
        return True
    try:
        if await redis.set(LEADER_KEY, _identity, nx=True, ex=LEADER_TTL):
            return True
        current = await redis.get(LEADER_KEY)
        if current and current.decode() == _identity:
            await redis.expire(LEADER_KEY, LEADER_TTL)
            return True
        return False
    except Exception as exc:  # noqa: BLE001
        logger.warning("home: leader check failed: %s", exc)
        return True


async def refresh_tile(tile: Tile, ctx: Ctx) -> dict[str, Any]:
    try:
        data = await asyncio.wait_for(tile.compute(ctx), timeout=TILE_TIMEOUT)
        error = None
    except Exception as exc:  # noqa: BLE001
        logger.warning("home tile %s failed: %s", tile.id, exc)
        previous = await cache.cache_get(tile_key(tile.id))
        data = (previous or {}).get("data")
        error = "Data is not available right now"
    entry = {"data": data, "error": error, "updated_at": datetime.now(timezone.utc).isoformat()}
    await cache.cache_set(tile_key(tile.id), entry, ttl=max(tile.refresh * 10, 900))
    return entry


async def refresh_due(force: bool = False) -> int:
    now = time.monotonic()
    due = [t for t in TILES if force or now - _last_run.get(t.id, 0) >= t.refresh]
    if not due:
        return 0
    ctx = Ctx(prom=PrometheusClient(settings.prometheus_url))
    for t in due:
        _last_run[t.id] = now
    await asyncio.gather(*[refresh_tile(t, ctx) for t in due])
    return len(due)


async def refresh_forever() -> None:
    while True:
        try:
            if await _is_leader():
                await refresh_due()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("home tile refresh failed: %s", exc)
        await asyncio.sleep(TICK_SECONDS)


def start() -> asyncio.Task:
    return asyncio.create_task(refresh_forever(), name="home-tiles")


async def enabled_modules(db: AsyncSession, principal: Principal) -> set[str]:
    from app.routers.modules import _effective_modules

    return {m["key"] for m in await _effective_modules(db, principal) if m.get("enabled")}


def visible_tiles(principal: Principal, modules: set[str]) -> list[Tile]:
    return [t for t in TILES if t.module in modules and (principal.is_admin or not t.admin_only)]


def ordered(order: Optional[list[str]], allowed: list[str]) -> list[str]:
    """User order first, then any tile the user has not placed yet in default order."""
    seen = [t for t in (order or []) if t in allowed]
    return seen + [t for t in DEFAULT_ORDER if t in allowed and t not in seen]


async def layout(db: AsyncSession, user: User, principal: Principal) -> dict[str, Any]:
    row = await db.get(UserHomeLayout, user.id)
    allowed = [t.id for t in visible_tiles(principal, await enabled_modules(db, principal))]
    return {
        "order": ordered(row.tile_order if row else None, allowed),
        "hidden": [t for t in (row.hidden if row else []) if t in allowed],
        "customized": bool(row and (row.tile_order or row.hidden)),
    }


async def save_layout(db: AsyncSession, user: User, principal: Principal,
                      order: Optional[list[str]], hidden: Optional[list[str]]) -> dict[str, Any]:
    row = await db.get(UserHomeLayout, user.id) or UserHomeLayout(user_id=user.id, hidden=[])
    if order is not None:
        row.tile_order = [t for t in dict.fromkeys(order) if t in BY_ID]
    if hidden is not None:
        row.hidden = [t for t in dict.fromkeys(hidden) if t in BY_ID]
    db.add(row)
    await db.commit()
    return await layout(db, user, principal)


async def reset_layout(db: AsyncSession, user: User, principal: Principal) -> dict[str, Any]:
    row = await db.get(UserHomeLayout, user.id)
    if row:
        await db.delete(row)
        await db.commit()
    return await layout(db, user, principal)


async def tiles_for(db: AsyncSession, user: User, principal: Principal) -> dict[str, Any]:
    lay = await layout(db, user, principal)
    grafana = settings.grafana_base_url if "monitoring" in await enabled_modules(db, principal) else None
    entries = await asyncio.gather(*[cache.cache_get(tile_key(t)) for t in lay["order"]])
    missing = [BY_ID[t] for t, e in zip(lay["order"], entries) if e is None and t not in lay["hidden"]]
    if missing:
        ctx = Ctx(prom=PrometheusClient(settings.prometheus_url))
        fresh = dict(zip([t.id for t in missing], await asyncio.gather(*[refresh_tile(t, ctx) for t in missing])))
        entries = [e if e is not None else fresh.get(t) for t, e in zip(lay["order"], entries)]
    return {
        **lay,
        "tiles": [{**BY_ID[t].meta(), **(e or {"data": None, "error": None, "updated_at": None})}
                  for t, e in zip(lay["order"], entries)],
        "server_time": datetime.now(timezone.utc).isoformat(),
        "grafana_url": grafana or None,
    }

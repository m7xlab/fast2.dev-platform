"""Who is using the console right now.

Every authenticated request marks its user as seen. A user counts as
online while they were seen within ``ONLINE_WINDOW`` seconds. Counts are
unique people, not browser tabs or sessions.
"""
from __future__ import annotations

import logging
import time

from app.services.stats import cache

logger = logging.getLogger("control_plane.presence")

KEY = "presence:seen"
ONLINE_WINDOW = 300
MARK_EVERY = 30
_last_mark: dict[str, float] = {}
_local_seen: dict[str, float] = {}


async def mark_seen(sub: str) -> None:
    now = time.time()
    if now - _last_mark.get(sub, 0) < MARK_EVERY:
        return
    _last_mark[sub] = now
    _local_seen[sub] = now
    redis = await cache._get_redis()
    if redis is None:
        return
    try:
        await redis.zadd(KEY, {sub: now})
    except Exception as exc:  # noqa: BLE001
        logger.warning("presence: mark failed: %s", exc)


async def online_count(window: int = ONLINE_WINDOW) -> int:
    cutoff = time.time() - window
    redis = await cache._get_redis()
    if redis is not None:
        try:
            await redis.zremrangebyscore(KEY, "-inf", cutoff)
            return int(await redis.zcard(KEY))
        except Exception as exc:  # noqa: BLE001
            logger.warning("presence: count failed: %s", exc)
    return sum(1 for ts in _local_seen.values() if ts >= cutoff)

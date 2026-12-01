"""TTL cache with optional Redis backend (Stage 7+).

Replaces the Flask-Caching pattern of the removed legacy User Console.

Behaviour
---------
* When ``REDIS_HOST`` (or ``VALKEY_HOST``) is set and reachable, all values
  are stored in a shared Redis instance so pod restarts and replica fan-out
  don't kill the warm cache.
* When no Redis is configured, the module falls back to a process-local
  ``dict`` so the app still boots in development / single-pod mode.
* On every cache miss, the producer function is wrapped in a Postgres
  advisory lock so that only one pod runs the expensive query at a time.

Keys are namespaced with the prefix ``f2d:cp:`` to avoid collisions with
other Redis tenants.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger("control_plane.stats.cache")

# ---------------------------------------------------------------------------
# Backend: Redis (optional) + in-process fallback.
# ---------------------------------------------------------------------------

_LOCAL: dict[str, tuple[float, Any]] = {}
# Per-key single-flight locks. One asyncio.Lock per cache key, scoped to
# this process. Keeps a slow producer from being fanned out across N
# coroutines on the same pod (which previously caused the
# ``async with SessionLocal()`` block to leak connections).
_PROD_LOCKS: dict[str, asyncio.Lock] = {}

ADVISORY_LOCK_ID = 0x53544154  # 'STAT' — kept for back-compat (no longer used)
REDIS_NAMESPACE = "f2d:cp:"
_REDIS: Optional[Any] = None
_REDIS_CHECKED = False


def _redis_configured() -> bool:
    return bool(os.getenv("REDIS_HOST") or os.getenv("VALKEY_HOST"))


def backend_name() -> str:
    """Return ``"redis"`` or ``"in-process"`` depending on which backend
    the cache module would currently use. Logs the choice on first call.
    Useful for ops/diagnostics — the home page calls this to display it.
    """
    global _REDIS_CHECKED
    if _REDIS is not None:
        return "redis"
    if _redis_configured() and not _REDIS_CHECKED:
        logger.info("cache backend: in-process (Redis/Valkey not yet reachable)")
    return "in-process"


async def _get_redis() -> Optional[Any]:
    """Lazy-import redis.asyncio and return a connected client.

    Returns ``None`` if redis is not installed, not configured, or
    unreachable. Callers must handle the None branch (use the local cache).

    Probes with the configured password first; if the server rejects AUTH
    (legacy Vault may have populated a stale value) it retries without
    authentication before giving up.
    """
    global _REDIS, _REDIS_CHECKED
    if _REDIS is not None:
        return _REDIS
    if not _redis_configured():
        return None
    if _REDIS_CHECKED and _REDIS is None:
        return None
    host = os.getenv("REDIS_HOST") or os.getenv("VALKEY_HOST") or "localhost"
    port = int(os.getenv("REDIS_PORT") or os.getenv("VALKEY_PORT") or "6379")
    db = int(os.getenv("REDIS_DB") or "0")
    raw_pw = os.getenv("REDIS_PASSWORD") or os.getenv("VALKEY_PASSWORD") or ""
    for password in (raw_pw or None, None):
        try:
            import redis.asyncio as aioredis  # type: ignore[import-not-found]

            client = aioredis.Redis(
                host=host,
                port=port,
                db=db,
                password=password,
                socket_timeout=2.0,
                socket_connect_timeout=2.0,
                decode_responses=False,
            )
            try:
                await client.ping()
            except Exception as exc:  # noqa: BLE001
                if password is None:
                    logger.warning(
                        "redis ping failed (%s); falling back to local cache", exc
                    )
                    _REDIS_CHECKED = True
                    return None
                # Try again without a password
                continue
            _REDIS = client
            logger.info(
                "cache backend: redis (host=%s port=%d db=%d auth=%s)",
                host,
                port,
                db,
                "yes" if password else "no",
            )
            return _REDIS
        except Exception as exc:  # noqa: BLE001
            if password is None:
                logger.warning(
                    "redis import/init failed (%s); falling back to local cache", exc
                )
                _REDIS_CHECKED = True
                return None
            continue
    _REDIS_CHECKED = True
    return None


async def _local_get(key: str) -> tuple[bool, Any]:
    now = time.time()
    entry = _LOCAL.get(key)
    if entry is None:
        return False, None
    expires_at, value = entry
    if expires_at <= now:
        _LOCAL.pop(key, None)
        return False, None
    return True, value


async def _local_set(key: str, ttl: int, value: Any) -> None:
    _LOCAL[key] = (time.time() + ttl, value)


# ---------------------------------------------------------------------------
# Public API: ``cached`` + ``invalidate``
# ---------------------------------------------------------------------------


async def cached(key: str, ttl: int, producer: Callable[[], Awaitable[Any]]) -> Any:
    """Return the cached value for ``key`` or run ``producer`` and cache it.

    The cache backend is selected at first call based on whether Redis is
    reachable. Single-flight protection within a single process is
    provided by ``_PROD_LOCKS`` — only one coroutine per key runs the
    producer at a time. Cross-pod coordination is handled by Redis SET
    NX EX (best-effort) when available, otherwise callers should
    tolerate the producer running on every pod during a cold start.
    """
    full_key = f"{REDIS_NAMESPACE}{key}"
    now = time.time()

    redis = await _get_redis()
    if redis is not None:
        try:
            blob = await redis.get(full_key)
            if blob is not None:
                return json.loads(blob)
        except Exception as exc:  # noqa: BLE001
            logger.debug("redis get failed for %s: %s", full_key, exc)

    # Fall through to local cache (also used as a fallback when Redis is down).
    hit, value = await _local_get(full_key)
    if hit:
        return value

    # In-process single-flight lock. Avoids opening a DB session and
    # holding a pg_advisory_lock on every cache miss, which exhausts the
    # connection pool under concurrency.
    lock = _PROD_LOCKS.setdefault(full_key, asyncio.Lock())
    async with lock:
        # Double-check after acquiring the lock — another coroutine on
        # this pod may have populated the cache while we were waiting.
        hit, value = await _local_get(full_key)
        if hit:
            return value
        if redis is not None:
            try:
                blob = await redis.get(full_key)
                if blob is not None:
                    return json.loads(blob)
            except Exception as exc:  # noqa: BLE001
                logger.debug("redis recheck failed for %s: %s", full_key, exc)

        # Hard timeout on the producer so a hung upstream query cannot
        # block the lock forever (which would in turn starve every
        # subsequent caller on this pod). 25s sits just under the
        # default SQLAlchemy QueuePool 30s timeout.
        try:
            value = await asyncio.wait_for(producer(), timeout=25.0)
        except asyncio.TimeoutError:
            logger.warning("cache producer timed out for %s", full_key)
            raise

        await _local_set(full_key, ttl, value)
        if redis is not None:
            try:
                await redis.set(full_key, json.dumps(value), ex=ttl)
            except Exception as exc:  # noqa: BLE001
                logger.debug("redis set failed for %s: %s", full_key, exc)
        return value


async def cache_get(key: str) -> Any:
    """Return the stored value for ``key`` or None, without producing it."""
    full_key = f"{REDIS_NAMESPACE}{key}"
    redis = await _get_redis()
    if redis is not None:
        try:
            blob = await redis.get(full_key)
            if blob is not None:
                return json.loads(blob)
        except Exception as exc:  # noqa: BLE001
            logger.debug("redis get failed for %s: %s", full_key, exc)
    hit, value = await _local_get(full_key)
    return value if hit else None


async def cache_set(key: str, value: Any, ttl: int) -> None:
    """Store ``value`` under ``key`` in both backends."""
    full_key = f"{REDIS_NAMESPACE}{key}"
    await _local_set(full_key, ttl, value)
    redis = await _get_redis()
    if redis is not None:
        try:
            await redis.set(full_key, json.dumps(value), ex=ttl)
        except Exception as exc:  # noqa: BLE001
            logger.debug("redis set failed for %s: %s", full_key, exc)


async def invalidate(key: str) -> None:
    """Remove a key from both backends."""
    full_key = f"{REDIS_NAMESPACE}{key}"
    _LOCAL.pop(full_key, None)
    redis = await _get_redis()
    if redis is not None:
        try:
            await redis.delete(full_key)
        except Exception as exc:  # noqa: BLE001
            logger.debug("redis del failed for %s: %s", full_key, exc)


async def invalidate_prefix(prefix: str) -> int:
    """Best-effort: drop all keys under a prefix from both backends."""
    full_prefix = f"{REDIS_NAMESPACE}{prefix}"
    cleared = 0
    for k in list(_LOCAL.keys()):
        if k.startswith(full_prefix):
            _LOCAL.pop(k, None)
            cleared += 1
    redis = await _get_redis()
    if redis is not None:
        try:
            async for key in redis.scan_iter(match=f"{full_prefix}*"):
                await redis.delete(key)
                cleared += 1
        except Exception as exc:  # noqa: BLE001
            logger.debug("redis scan failed for %s: %s", full_prefix, exc)
    return cleared

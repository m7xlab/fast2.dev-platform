"""Redis-backed session store for the control plane.

Starlette 1.x ships with only a signed-cookie ``SessionMiddleware`` (the
``SessionInterface`` plugin point was removed). For per-user state that
should survive pod restarts and be shared across replicas, we ship our
own store:

    from app.services.session_store import get_session_store
    store = get_session_store()
    await store.set(user_id, {"key": "value"})
    data = await store.get(user_id)

Backed by the same Valkey instance as ``app.services.stats.cache``. Falls
back to a process-local dict if Valkey is unreachable so the app still
boots.

Used by ``app/routers/sessions.py`` for the /api/session diagnostic
endpoint, which verifies that sessions persist
across pod restarts.
"""
from __future__ import annotations

import json
import logging
import os
from functools import lru_cache
from typing import Any, Dict, Optional

logger = logging.getLogger("control_plane.session")

SESSION_NAMESPACE = "f2d:cp:server-session:"


class RedisSessionStore:
    """Per-user key/value store backed by Redis (or in-process fallback)."""

    def __init__(self) -> None:
        self.redis_host = os.getenv("REDIS_HOST") or os.getenv("VALKEY_HOST")
        self.redis_port = int(os.getenv("REDIS_PORT") or os.getenv("VALKEY_PORT") or "6379")
        self.redis_db = int(os.getenv("REDIS_DB") or "0")
        # Treat empty password as no-password — many deployers populate
        # REDIS_PASSWORD with a stale value from upstream Vault paths. We
        # probe with the configured password first, then fall back to
        # no-password if the server rejects AUTH.
        raw_pw = os.getenv("REDIS_PASSWORD") or os.getenv("VALKEY_PASSWORD") or ""
        self.redis_password = raw_pw if raw_pw else None
        self._redis: Optional[Any] = None
        self._redis_checked = False
        self._local: Dict[str, Dict[str, Any]] = {}

    async def _get_redis(self) -> Optional[Any]:
        if self._redis is not None:
            return self._redis
        if not self.redis_host or self._redis_checked:
            return None
        for pw in (self.redis_password, None):
            try:
                import redis.asyncio as aioredis  # type: ignore

                client = aioredis.Redis(
                    host=self.redis_host,
                    port=self.redis_port,
                    db=self.redis_db,
                    password=pw,
                    socket_timeout=1.0,
                    socket_connect_timeout=1.0,
                    decode_responses=False,
                )
                await client.ping()
                self._redis = client
                self._redis_checked = True
                logger.info(
                    "server session store: redis (host=%s db=%d auth=%s)",
                    self.redis_host,
                    self.redis_db,
                    "yes" if pw else "no",
                )
                return client
            except Exception as exc:  # noqa: BLE001
                if pw is None:
                    logger.warning(
                        "server session store: redis unavailable (%s); using in-process fallback",
                        exc,
                    )
                    self._redis_checked = True
                    return None
                # Try again without auth
                continue
        self._redis_checked = True
        return None

    async def get(self, key: str) -> Dict[str, Any]:
        """Return the JSON blob for ``key`` (empty dict if missing)."""
        redis = await self._get_redis()
        if redis is not None:
            try:
                blob = await redis.get(f"{SESSION_NAMESPACE}{key}")
                if blob:
                    return json.loads(blob)
            except Exception as exc:  # noqa: BLE001
                logger.debug("redis session get failed: %s", exc)
        return dict(self._local.get(key, {}))

    async def set(self, key: str, value: Dict[str, Any], ttl: int = 1800) -> None:
        """Persist ``value`` for ``key`` with TTL seconds."""
        redis = await self._get_redis()
        payload = json.dumps(value)
        if redis is not None:
            try:
                await redis.set(f"{SESSION_NAMESPACE}{key}", payload, ex=ttl)
                return
            except Exception as exc:  # noqa: BLE001
                logger.debug("redis session set failed: %s", exc)
        self._local[key] = value

    async def delete(self, key: str) -> None:
        """Drop the entry for ``key``."""
        redis = await self._get_redis()
        if redis is not None:
            try:
                await redis.delete(f"{SESSION_NAMESPACE}{key}")
            except Exception as exc:  # noqa: BLE001
                logger.debug("redis session del failed: %s", exc)
        self._local.pop(key, None)

    def backend_name(self) -> str:
        if self._redis is not None:
            return "redis"
        return "redis-configured" if self.redis_host else "in-process"


@lru_cache(maxsize=1)
def get_session_store() -> RedisSessionStore:
    """Return a process-wide singleton."""
    return RedisSessionStore()

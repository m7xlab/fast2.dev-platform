"""Distributed primitives: idempotency, global concurrency, queue depth."""

from __future__ import annotations

import hashlib
from typing import Any

from redis import Redis

from dbt_api_server.config import Settings
from dbt_api_server.errors import QueueFullError
from dbt_api_server.logging import get_logger

log = get_logger(__name__)

# Atomic check-and-increment. Returns 1 if we got a slot, 0 if we hit the
# global ceiling. Encoded as Lua so a check+set on the same key cannot race
# with another dispatcher across pods.
_ACQUIRE_CONCURRENCY = """
local inflight = tonumber(redis.call('GET', KEYS[1]) or '0')
local ceiling = tonumber(ARGV[1])
if inflight >= ceiling then
  return 0
end
redis.call('INCR', KEYS[1])
return 1
"""

# One-minute ceiling, so a crashed pod doesn't strand the counter forever.
_INFLIGHT_TTL_S = 60


class IdempotencyKey:
    """Hashed client-supplied task_id (or auto-generated) for replay protection."""

    def __init__(self, client: Redis, ttl_s: int = 600) -> None:
        self._r = client
        self._ttl_s = ttl_s

    def normalise(self, value: str) -> str:
        """Hash long keys so they fit inside the Redis key-length cap."""
        return hashlib.sha256(value.encode()).hexdigest()

    def claim(self, normalised: str, run_id: str) -> str | None:
        """Reserve `normalised` for `run_id`, returning the existing run_id if any.

        Returns None on a fresh claim, or the previously-stored run_id when
        the same key arrives twice. Celery task_id is itself a UUID, but
        clients (Airflow retries) sometimes replay, so this is a real case.
        """
        ok = self._r.set(f"dbt-api:idem:{normalised}", run_id, nx=True, ex=self._ttl_s)
        if ok:
            return None
        existing: Any = self._r.get(f"dbt-api:idem:{normalised}")
        if isinstance(existing, bytes):
            existing = existing.decode()
        return str(existing) if existing else None


class ConcurrencyGate:
    """Fleet-wide ceiling on simultaneously-running dbt invocations.

    The ceiling should track the warehouse, not the pods: past it, extra
    workers just move the queue and add cost. The gate is the single point
    that enforces this across pods.
    """

    def __init__(self, client: Redis, settings: Settings) -> None:
        self._r = client
        self._ceiling = settings.global_max_concurrency
        self._inflight_key = "dbt-api:inflight"
        self._acquire = client.register_script(_ACQUIRE_CONCURRENCY)

    def try_acquire(self) -> bool:
        """Reserve a slot. Returns False if the ceiling is reached."""
        result: Any = self._acquire(keys=[self._inflight_key], args=[self._ceiling])
        if int(result) == 1:
            # Belt and suspenders: the counter has no per-row TTL, so if a
            # worker dies the slot could leak. The TTL on the *key* ensures
            # the counter resets after a minute of no traffic. Refresh the
            # TTL on every acquire so an active fleet never trips it.
            self._r.expire(self._inflight_key, _INFLIGHT_TTL_S)
            return True
        log.warning("global concurrency ceiling reached", ceiling=self._ceiling)
        return False

    def release(self) -> None:
        """Return a slot. Idempotent: never goes negative."""
        self._r.decr(self._inflight_key)

    def inflight(self) -> int:
        """Current in-flight count, mostly for /metrics."""
        raw: Any = self._r.get(self._inflight_key)
        if raw is None:
            return 0
        try:
            return int(raw)
        except (TypeError, ValueError):
            return 0

    @property
    def ceiling(self) -> int:
        """Configured ceiling (read-only)."""
        return self._ceiling


def queue_depth(client: Redis, queue_name: str) -> int:
    """Approximate depth of a Celery queue.

    LLEN is O(1). We don't try to be exact under churn; this exists so the
    API can answer "how busy are we" cheaply and so the gate above can
    reject new requests when the queue is overwhelming workers.
    """
    raw: Any = client.llen(queue_name)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def check_queue_capacity(client: Redis, settings: Settings, queue_name: str) -> None:
    """Reject with QueueFullError if the queue has overflowed the cap."""
    depth = queue_depth(client, queue_name)
    if depth >= settings.max_queue_depth:
        raise QueueFullError(
            f"queue {queue_name!r} at {depth}/{settings.max_queue_depth}",
            depth=depth,
            capacity=settings.max_queue_depth,
        )

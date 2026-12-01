"""Read-through cache for f2dc report payloads.

Mirrors the ``app/f2dq_engine/cache.py`` contract (``get_report`` /
``set_report`` / ``invalidate_project``) so the f2dc router's hot reads —
the gzip data payload and the ``api/v1/`` docs — don't re-read the reports
PVC on every SPA poll.

Layout
------
* L1 — process-local ``cachetools.TTLCache(maxsize=128, ttl=60s)``.
* L2 — Valkey (Redis-protocol) when ``F2DC_CACHE_URL`` resolves; graceful
  degrade to "miss" / no-op when it is unreachable — the request never 500s
  on cache problems.

Cache key scheme: ``f2dc:v1:<project>:<artefact>`` (bump ``v1`` to bust).

Telemetry off by construction — no outbound HTTP from the cache.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Optional

from cachetools import TTLCache

_log = logging.getLogger("control_plane.f2dc_engine.cache")

#: Artefacts the router serves through the cache.
REPORT_ARTEFACTS = ("data_json", "data_gz")

_CACHE_PREFIX = "f2dc:v1"


class F2dcCache:
    """L1 TTL + optional L2 Valkey cache for f2dc report artefacts."""

    def __init__(self, url: "str | None" = None, ttl: int = 60) -> None:
        self._l1: TTLCache = TTLCache(maxsize=128, ttl=ttl)
        self._lock = threading.Lock()
        self._pool = None
        if url:
            try:
                import redis  # noqa: PLC0415 — optional dependency

                self._pool = redis.ConnectionPool.from_url(
                    url,
                    socket_connect_timeout=0.5,
                    socket_timeout=0.5,
                    decode_responses=False,
                )
            except Exception as exc:  # noqa: BLE001 — cache must never sink a request
                _log.warning("f2dc cache: Valkey unavailable at startup (%s)", exc)
                self._pool = None

    # -- keys ---------------------------------------------------------------

    @staticmethod
    def _key(project: str, artefact: str) -> str:
        return f"{_CACHE_PREFIX}:{project}:{artefact}"

    # -- public API ---------------------------------------------------------

    def get_report(self, project: str, artefact: str) -> "tuple[Optional[bytes], Optional[str]]":
        """Return ``(payload, content_type)`` on a hit, ``(None, None)`` on a miss."""
        key = self._key(project, artefact)
        with self._lock:
            hit = self._l1.get(key)
        if hit is not None:
            return hit
        if self._pool is not None:
            try:
                import redis  # noqa: PLC0415

                client = redis.Redis(connection_pool=self._pool)
                blob = client.get(key)
                if blob is not None:
                    content_type = "application/json"
                    value = (blob, content_type)
                    with self._lock:
                        self._l1[key] = value
                    return value
            except Exception as exc:  # noqa: BLE001
                _log.debug("f2dc cache L2 miss (%s)", exc)
        return None, None

    def set_report(
        self, project: str, artefact: str, payload: bytes, content_type: str = "application/json"
    ) -> None:
        key = self._key(project, artefact)
        value = (payload, content_type)
        with self._lock:
            self._l1[key] = value
        if self._pool is not None:
            try:
                import redis  # noqa: PLC0415

                client = redis.Redis(connection_pool=self._pool)
                client.setex(key, 300, payload)
            except Exception as exc:  # noqa: BLE001
                _log.debug("f2dc cache L2 write skipped (%s)", exc)

    def invalidate_project(self, project: str) -> None:
        with self._lock:
            for artefact in REPORT_ARTEFACTS:
                self._l1.pop(self._key(project, artefact), None)
        if self._pool is not None:
            try:
                import redis  # noqa: PLC0415

                client = redis.Redis(connection_pool=self._pool)
                for artefact in REPORT_ARTEFACTS:
                    client.delete(self._key(project, artefact))
            except Exception as exc:  # noqa: BLE001
                _log.debug("f2dc cache L2 invalidate skipped (%s)", exc)

    def clear(self) -> None:
        with self._lock:
            self._l1.clear()


_cache: Optional[F2dcCache] = None
_cache_lock = threading.Lock()


def get_cache() -> F2dcCache:
    """Process-wide cache instance (L2 URL from ``F2DC_CACHE_URL`` when set)."""
    global _cache
    with _cache_lock:
        if _cache is None:
            import os  # noqa: PLC0415

            _cache = F2dcCache(url=os.environ.get("F2DC_CACHE_URL"))
        return _cache


def reset_cache_for_tests() -> None:  # pragma: no cover — test hook
    global _cache
    with _cache_lock:
        _cache = None


def get_report(project: str, artefact: str) -> "tuple[Optional[bytes], Optional[str]]":
    return get_cache().get_report(project, artefact)


def set_report(
    project: str, artefact: str, payload: bytes, content_type: str = "application/json"
) -> None:
    get_cache().set_report(project, artefact, payload, content_type)


def invalidate_project(project: str) -> None:
    get_cache().invalidate_project(project)

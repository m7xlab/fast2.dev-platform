"""Read-through cache for f2dq report JSON artefacts.

Wires a small, opinionated cache in front of the f2dq engine so
the SPA's hot reads (the seven JSON artefacts + the themed HTML view)
don't re-run the engine on every page load.

Layout
------
* L1 — process-local ``cachetools.TTLCache(maxsize=128, ttl=60s)`` that
  absorbs hot reads inside a single pod (e.g. the SPA refreshing every
  2s while an operator watches). One TTL window, no eviction policy
  beyond LRU.
* L2 — Valkey (Redis-protocol) when ``V2DQ_CACHE_URL`` resolves; the
  ``redis`` client (already in the CP image) talks to both Redis and
  Valkey. We use a ``ConnectionPool`` with sane timeouts (0.5s connect,
  0.5s op) so a slow or dead Valkey can't stall the request thread.

Cache key scheme
----------------
Every key is namespaced + versioned so a future JSON-shape change can
bust everything by bumping the prefix::

    f2dq:v1:<project>:<artefact>

The full set of ``<artefact>`` values is :data:`REPORT_ARTEFACTS`. The
themed HTML view is cached under the artefact name ``view_html``.

Read path (manual)
------------------
``get_report(project, artefact)`` returns either the cached payload
(bytes hit) or ``(None, None)`` on a cold miss. The caller is expected
to generate the payload and write it back via :func:`set_report`.

Manual regen path
------------------
``POST /api/f2dq/projects/{name}/generate`` always calls
:func:`invalidate_project` BEFORE re-running the engine, then writes the
new payloads back via :func:`set_report` as a write-through. Reads
never trigger generation.

Graceful degrade
----------------
If Valkey is unreachable, every method returns a sentinel ("miss" /
"no-op" / empty invalidation) instead of raising. Callers fall through
to direct generation; the user-facing request never 500s on cache
problems. The single L1 wrapper still works in that state — the L1 just
lasts 60s instead of indefinite.

Telemetry
---------
Counters are kept in :class:`CacheStats` and surfaced through
``/api/f2dq/engine/status`` (see :mod:`app.f2dq_engine.api`). Each
hit/miss/invalidate emits a structured log line via the standard
``logging`` module — the format is ``f2dq.cache.<event>`` so an
operator can grep for it. (We use stdlib logging rather than
structlog here so this module has no new dependencies; the upstream
``fast2.dev`` convention is stdlib logging for engine-internal logs.)

Telemetry off by construction — no analytics SDK import, no outbound
HTTP, no subprocess. The cache is fully self-contained.
"""
from __future__ import annotations

import json
import logging
import os
import time as _time_mod
from dataclasses import dataclass, field
from typing import Any, Optional

# ``cachetools`` is a hard dependency (pyproject.toml).
from cachetools import TTLCache

# ``redis`` is a hard dependency at *runtime* (Dockerfile pins
# ``redis[hiredis]==5.2.1``). We import it lazily inside ``_connect``
# so the module loads on dev workstations that haven't pip-installed
# it yet — the L1 path keeps working in that state.
try:
    import redis  # type: ignore[import-not-found]
    from redis.exceptions import RedisError  # type: ignore[import-not-found]
    _REDIS_AVAILABLE = True
except ImportError:  # pragma: no cover - redis is in the CP image
    redis = None  # type: ignore[assignment]
    RedisError = Exception  # type: ignore[assignment, misc]
    _REDIS_AVAILABLE = False

_log = logging.getLogger("control_plane.f2dq_engine.cache")


# ---------------------------------------------------------------------------
# Public constants
# ---------------------------------------------------------------------------

# Cache key prefix. Bump ``v1`` to ``v2`` when the JSON shape of any
# artefact changes; the new keyspace is empty, the old one is
# orphaned and Valkey's LRU evicts it.
KEY_VERSION = "v1"

# Per-project artefact names cached in the L2 store. The themed HTML
# view is appended below as ``view_html``.
REPORT_ARTEFACTS: tuple[str, ...] = (
    "monitored",
    "overview",
    "alerts",
    "schema_changes",
    "tests_history",
    "table_samples",  # engine writes ``table_samples.json``; cache key
                      # uses the stem so the JSON file convention stays
                      # the same. Without this entry, ``make_key``
                      # raised ``ValueError("unknown artefact: ...")``
                      # on every ``/samples`` read and 500'd the SPA.
    "dbt_manifest",  # engine writes ``dbt_manifest.json``; cache key uses
                     # the stem so the JSON file convention stays the same.
    # ``tables_index.json`` is a one-row-per-
    # model pre-aggregation (project picker / TablesPage reads this
    # first; the full overview.json is only fetched for the selected
    # model). For a 200-model project the index is ~30 KB vs the full
    # overview which is ~6 MB.
    "tables_index",
    # ``metadata.json`` is written by the engine on every run and is
    # read by the SPA (``fetch('metadata.json')`` in the data
    # orchestrator). A missing entry here makes ``make_key`` raise
    # ``ValueError("unknown artefact: metadata")``, which surfaces as a
    # 500 and aborts the orchestrator's ``Promise.all``.  Any ``_FILENAME_TO_ARTEFACT`` entry must
    # have a matching name here; ``tests/test_f2dq_cache.py`` asserts
    # the two lists stay in sync so this cannot regress silently.
    "metadata",
    # NOTE: ``manifest`` and ``quality`` from the original spec map to
    # different things in the engine:
    # * ``manifest.json`` is the operator-curated dbt artefact, but
    #   the clean-rewrite engine emits ``dbt_manifest.json`` instead —
    #   cached above.
    # * ``quality.json`` is the operator-curated baseline at the dbt
    #   project root, NOT an engine artefact. It is read by the engine
    #   at generate-time but never produced by us, so it has no cache
    #   key. See RISKS in the design doc.
)

# Themed HTML view lives in its own artefact slot so the cache layer
# doesn't conflate JSON and string payloads.
HTML_ARTEFACT = "view_html"

ALL_ARTEFACTS: tuple[str, ...] = (*REPORT_ARTEFACTS, HTML_ARTEFACT)


def make_key(project: str, artefact: str) -> str:
    """Build the L2 cache key for ``(project, artefact)``.

    Public so tests can assert the namespace without depending on the
    private ``_key_for`` helper.
    """
    if artefact not in ALL_ARTEFACTS:
        raise ValueError(f"unknown artefact: {artefact}")
    return f"f2dq:{KEY_VERSION}:{project}:{artefact}"


def project_prefix(project: str) -> str:
    """Prefix shared by every artefact belonging to one project.

    Used by :func:`invalidate_project` for an O(1) ``SCAN`` / ``DEL``
    pattern match.
    """
    return f"f2dq:{KEY_VERSION}:{project}:"


# ---------------------------------------------------------------------------
# Stats
# ---------------------------------------------------------------------------


@dataclass
class CacheStats:
    """Counters surfaced via ``/api/f2dq/engine/status``.

    ``hits`` / ``misses`` count L2 reads. The L1 wrapper absorbs hot
    reads without touching Valkey; L1 hits are also counted as
    ``hits`` so the overall cache effectiveness is visible.

    ``last_regen_at`` / ``last_regen_duration_seconds`` are set by the
    caller (the ``/generate`` endpoint) on every manual-regen run.
    """

    hits: int = 0
    misses: int = 0
    errors: int = 0
    invalidations: int = 0
    last_regen_at: Optional[str] = None
    last_regen_duration_seconds: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "hits": self.hits,
            "misses": self.misses,
            "errors": self.errors,
            "invalidations": self.invalidations,
            "last_regen_at": self.last_regen_at,
            "last_regen_duration_seconds": self.last_regen_duration_seconds,
        }


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------


class F2dqCache:
    """Two-tier cache for the f2dq engine.

    Lifetime: a single module-level singleton (``get_cache()``). The
    underlying ``redis.Redis`` client is created lazily on first use
    so that a dev workstation with no Valkey still imports cleanly.
    """

    # L1 window. 1 minute is enough to absorb SPA poll loops (the
    # ``/regen-status`` endpoint is polled every 2s by the SPA).
    L1_TTL_SECONDS: float = 60.0
    L1_MAXSIZE: int = 128

    # L2 op timeouts. Anything slower than this we treat as a cache
    # outage and degrade gracefully.
    CONNECT_TIMEOUT_SECONDS: float = 0.5
    OP_TIMEOUT_SECONDS: float = 0.5

    def __init__(self, url: Optional[str] = None) -> None:
        self._url = url or os.environ.get("V2DQ_CACHE_URL", "")
        # Default URL for local dev: redis://localhost:6379/0 — the
        # operator can set V2DQ_CACHE_URL explicitly to override.
        self._client: Optional["redis.Redis[Any]"] = None
        self._l1: TTLCache[str, Any] = TTLCache(
            maxsize=self.L1_MAXSIZE, ttl=self.L1_TTL_SECONDS
        )
        self.stats = CacheStats()
        # ``_last_status`` is one of: "unknown" (never connected),
        # "ok", "down". Surfaced via the status endpoint.
        self._last_status: str = "unknown"
        # Cache stats sentinel for the status endpoint: ``True`` iff
        # the L2 was reachable at any point in this process lifetime.
        self._ever_ok: bool = False

    # -- configuration -----------------------------------------------------

    @property
    def url(self) -> str:
        return self._url

    @property
    def backend(self) -> str:
        """Human-readable backend description for ``/engine/status``."""
        if self._client is not None:
            return "l1+cachetools+l2+redis"
        if self._url:
            return "l1+cachetools+l2_unreachable"
        return "l1+cachetools"

    # -- connection --------------------------------------------------------

    def _connect(self) -> "redis.Redis[Any]":
        """Return the singleton Redis client, connecting lazily.

        Raises ``RedisError`` if the client can't be instantiated from
        the configured URL. Callers MUST treat that as a cache outage
        (degrade gracefully) — they should never let it bubble up to
        the user-facing endpoint.
        """
        if self._client is not None:
            return self._client
        if not self._url:
            raise RedisError("V2DQ_CACHE_URL is not set")
        if not _REDIS_AVAILABLE or redis is None:
            raise RedisError(
                "redis package is not installed; L2 cache disabled"
            )
        # ``decode_responses=False`` — we store JSON bytes so we have
        # one canonical representation on the wire (matching the
        # ``atomic_write`` payload in ``generate.py``).
        self._client = redis.Redis.from_url(
            self._url,
            socket_connect_timeout=self.CONNECT_TIMEOUT_SECONDS,
            socket_timeout=self.OP_TIMEOUT_SECONDS,
            decode_responses=False,
        )
        return self._client

    def ping(self) -> bool:
        """Test the L2 connection. Used by ``/health`` and tests."""
        try:
            client = self._connect()
            client.ping()
            self._last_status = "ok"
            self._ever_ok = True
            return True
        except Exception as exc:  # noqa: BLE001
            self._record_error(exc, op="ping")
            return False

    # -- read / write ------------------------------------------------------

    def get_report(self, project: str, artefact: str) -> Optional[Any]:
        """Return the cached payload for ``(project, artefact)``.

        Returns ``None`` on a cold miss OR on cache outage — the caller
        is expected to fall through to direct generation. The L1 and
        L2 paths are logged separately so an operator can see where
        the miss came from.
        """
        key = make_key(project, artefact)
        # L1 first.
        try:
            l1_hit = self._l1.get(key)
        except Exception as exc:  # noqa: BLE001
            self._record_error(exc, op="l1_get")
            l1_hit = None
        if l1_hit is not None:
            self.stats.hits += 1
            self._last_status = "ok" if self._ever_ok else self._last_status
            _log.info(
                "f2dq.cache.hit project=%s artefact=%s tier=l1",
                project, artefact,
            )
            return l1_hit
        # L2.
        try:
            client = self._connect()
            raw = client.get(key)
        except Exception as exc:  # noqa: BLE001
            self._record_error(exc, op="l2_get")
            raw = None
        if raw is None:
            self.stats.misses += 1
            _log.info(
                "f2dq.cache.miss project=%s artefact=%s tier=l2",
                project, artefact,
            )
            return None
        try:
            payload: Any = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            # Corrupt entry — drop it and report a miss.
            self._record_error(exc, op="l2_decode")
            self.stats.misses += 1
            try:
                client.delete(key)
            except Exception:  # noqa: BLE001
                pass
            return None
        # Populate L1 so the next read stays in-process.
        try:
            self._l1[key] = payload
        except Exception as exc:  # noqa: BLE001
            self._record_error(exc, op="l1_set")
        self.stats.hits += 1
        self._last_status = "ok"
        self._ever_ok = True
        _log.info(
            "f2dq.cache.hit project=%s artefact=%s tier=l2",
            project, artefact,
        )
        return payload

    def set_report(
        self,
        project: str,
        artefact: str,
        payload: Any,
        *,
        ttl_seconds: Optional[int] = None,
    ) -> None:
        """Write-through both tiers. Never raises.

        ``ttl_seconds=None`` means "no expiry" — the cache is
        effectively permanent until the next manual regen. This
        matches the spec ("no TTL-driven refresh").
        """
        key = make_key(project, artefact)
        # L1 first (in-process is cheap).
        try:
            self._l1[key] = payload
        except Exception as exc:  # noqa: BLE001
            self._record_error(exc, op="l1_set")
        # L2 next.
        try:
            client = self._connect()
            body = json.dumps(payload, sort_keys=False).encode("utf-8")
            if ttl_seconds is None:
                client.set(key, body)
            else:
                client.set(key, body, ex=ttl_seconds)
            self._last_status = "ok"
            self._ever_ok = True
        except Exception as exc:  # noqa: BLE001
            self._record_error(exc, op="l2_set")
            return
        _log.info(
            "f2dq.cache.write project=%s artefact=%s tier=l2 ttl=%s",
            project, artefact, ttl_seconds,
        )

    def invalidate_project(self, project: str) -> int:
        """Drop every cache entry for ``project``.

        Called by ``POST /api/f2dq/projects/{name}/generate`` before
        re-running the engine, and again after a successful run if
        the operator wants a guaranteed clean state. Returns the
        number of L2 keys deleted (best-effort — 0 on L2 outage).
        """
        prefix = project_prefix(project)
        # L1 first: drop matching keys.
        l1_dropped = 0
        try:
            for k in list(self._l1.keys()):
                if isinstance(k, str) and k.startswith(prefix):
                    del self._l1[k]
                    l1_dropped += 1
        except Exception as exc:  # noqa: BLE001
            self._record_error(exc, op="l1_invalidate")
        # L2: SCAN by prefix + DEL. We avoid ``KEYS`` because it blocks
        # the Valkey event loop on large keyspaces.
        l2_dropped = 0
        try:
            client = self._connect()
            deleted = 0
            for raw_key in client.scan_iter(match=f"{prefix}*", count=200):
                # ``scan_iter`` returns ``bytes`` when
                # ``decode_responses=False``.
                client.delete(raw_key)
                deleted += 1
            l2_dropped = deleted
            self.stats.invalidations += 1
            self._last_status = "ok"
            self._ever_ok = True
        except Exception as exc:  # noqa: BLE001
            self._record_error(exc, op="l2_invalidate")
        _log.info(
            "f2dq.cache.invalidate project=%s l1_dropped=%d l2_dropped=%d",
            project, l1_dropped, l2_dropped,
        )
        return l2_dropped

    # -- helpers -----------------------------------------------------------

    def _record_error(self, exc: BaseException, *, op: str) -> None:
        """Mark the cache as down and bump the error counter.

        Never raises — the cache layer is best-effort.
        """
        self.stats.errors += 1
        self._last_status = "down"
        _log.warning(
            "f2dq.cache.error op=%s err=%s: %s",
            op, type(exc).__name__, exc,
        )

    def status_dict(self) -> dict[str, Any]:
        """Status blob for ``/api/f2dq/engine/status``."""
        return {
            "cache": self._last_status if self._ever_ok or self._last_status == "down" else "ok",
            "backend": self.backend,
            "url_configured": bool(self._url),
            "ever_ok": self._ever_ok,
            **self.stats.to_dict(),
        }


# ---------------------------------------------------------------------------
# Singleton + module-level helpers
# ---------------------------------------------------------------------------

_singleton: Optional[F2dqCache] = None


def get_cache() -> F2dqCache:
    """Return the module-level :class:`F2dqCache` singleton.

    The first call reads ``V2DQ_CACHE_URL`` from the environment. Tests
    that need a fresh instance call ``reset_cache()`` first.
    """
    global _singleton
    if _singleton is None:
        _singleton = F2dqCache()
    return _singleton


def reset_cache() -> None:
    """Drop the singleton. Tests only."""
    global _singleton
    _singleton = None
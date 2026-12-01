"""f2dq read-through cache tests.

Covers the four behaviours in the cache design doc:

  * Cold miss → regen → write-through → second read is a HIT.
  * Manual regen → invalidate → next read is a MISS → regen → warm.
  * Cache-down path: when ``V2DQ_CACHE_URL`` is unreachable, the
    read endpoint returns the generated payload without 500.
  * Stats surface through ``/api/f2dq/engine/status``.

We exercise both the L1 in-process wrapper and the L2 Valkey by
mocking the ``redis.Redis`` client (the CP image has ``redis[hiredis]
==5.2.1`` and we don't want to require a live Valkey for unit tests).
The mock is a tiny stand-in implementing ``get``/``set``/``delete``
plus ``scan_iter`` + ``ping``, which is all the cache module calls.
"""
from __future__ import annotations

import json
import os
from collections import OrderedDict
from pathlib import Path
from typing import Any, Iterable, Optional
from unittest.mock import patch

import pytest


# --- fakeredis-free in-memory Redis stand-in --------------------------------
# We don't take a `fakeredis` dependency in this turn (it would
# require a new optional extra); the cache module's surface is small
# enough that a hand-rolled double is clearer.


class FakeRedis:
    """In-memory stand-in for ``redis.Redis`` covering the cache surface."""

    def __init__(self) -> None:
        self.store: "OrderedDict[bytes, bytes]" = OrderedDict()
        self.pings = 0
        self.scan_count = 100

    # --- connection / ping --------------------------------------------------
    def ping(self) -> bool:
        self.pings += 1
        return True

    # --- key/value ----------------------------------------------------------
    def get(self, key: bytes | str) -> Optional[bytes]:
        key_b = key if isinstance(key, bytes) else key.encode("utf-8")
        return self.store.get(key_b)

    def set(
        self,
        key: bytes | str,
        value: bytes | str,
        ex: Optional[int] = None,
    ) -> bool:
        key_b = key if isinstance(key, bytes) else key.encode("utf-8")
        value_b = value if isinstance(value, bytes) else value.encode("utf-8")
        self.store[key_b] = value_b
        return True

    def delete(self, *keys: bytes | str) -> int:
        removed = 0
        for k in keys:
            kb = k if isinstance(k, bytes) else k.encode("utf-8")
            if kb in self.store:
                del self.store[kb]
                removed += 1
        return removed

    # --- scan ---------------------------------------------------------------
    def scan_iter(
        self,
        match: Optional[str] = None,
        count: Optional[int] = None,
    ) -> Iterable[bytes]:
        # ``match`` is the only kwarg the cache module uses. We do a
        # Python-side glob because the cache keyspace is tiny in tests.
        import fnmatch

        self.scan_count = count or 100
        for kb in list(self.store.keys()):
            ks = kb.decode("utf-8")
            if fnmatch.fnmatchcase(ks, match or "*"):
                yield kb


def _patched_cache(monkeypatch: pytest.MonkeyPatch, fake: FakeRedis) -> Any:
    """Return an :class:`F2dqCache` with a stubbed Valkey client."""
    from app.f2dq_engine import cache as cache_mod

    cache_mod.reset_cache()
    monkeypatch.setenv("V2DQ_CACHE_URL", "redis://fake-local:6379/0")
    inst = cache_mod.get_cache()
    # Inject the fake client so ``_connect`` returns our stand-in
    # instead of trying to reach a real Valkey.
    inst._client = fake  # type: ignore[assignment]
    inst._url = "redis://fake-local:6379/0"
    return inst


# ---------------------------------------------------------------------------
# Key scheme
# ---------------------------------------------------------------------------


def test_make_key_versioned_and_namespaced() -> None:
    from app.f2dq_engine.cache import make_key

    assert make_key("carbid", "overview") == "f2dq:v1:carbid:overview"
    assert make_key("carbid", "view_html") == "f2dq:v1:carbid:view_html"


def test_make_key_rejects_unknown_artefact() -> None:
    from app.f2dq_engine.cache import make_key

    with pytest.raises(ValueError, match="unknown artefact"):
        make_key("carbid", "totally_made_up")


def test_table_samples_artefact_is_registered() -> None:
    """Regression: ``/samples`` 500'd because ``table_samples`` was
    missing from ``REPORT_ARTEFACTS``. ``make_key`` raised
    ``ValueError("unknown artefact: table_samples")`` and the read
    endpoint propagated it as a 500. See screenshot from
    ``2026-10-09`` Quality panel — every ``/samples`` request returned
    a 500 even after a successful generate. This test guards the
    fix by asserting the artefact is now first-class.
    """
    from app.f2dq_engine.cache import (
        ALL_ARTEFACTS,
        REPORT_ARTEFACTS,
        make_key,
    )

    assert "table_samples" in REPORT_ARTEFACTS
    assert "table_samples" in ALL_ARTEFACTS
    # And ``make_key`` no longer raises for it.
    assert (
        make_key("carbid_faker_sales", "table_samples")
        == "f2dq:v1:carbid_faker_sales:table_samples"
    )


def test_metadata_artefact_is_registered() -> None:
    """Regression: ``/api/f2dq/projects/<name>/metadata`` 500'd with
    ``{"error": "internal_error", "detail": "unknown artefact: metadata"}``.

    ``routers/f2dq.py::_FILENAME_TO_ARTEFACT`` already mapped
    ``"metadata.json" -> "metadata"``, but ``metadata`` was missing
    from ``REPORT_ARTEFACTS``, so ``make_key`` raised ``ValueError``
    and the read propagated as a 500. That 500 rejected the SPA data
    orchestrator's ``Promise.all``, discarding *every* other artefact
    and rendering the whole Quality page blank.
    """
    from app.f2dq_engine.cache import (
        ALL_ARTEFACTS,
        REPORT_ARTEFACTS,
        make_key,
    )

    assert "metadata" in REPORT_ARTEFACTS
    assert "metadata" in ALL_ARTEFACTS
    assert (
        make_key("carbid_faker_sales", "metadata")
        == "f2dq:v1:carbid_faker_sales:metadata"
    )


def test_router_artefact_map_is_subset_of_cache_artefacts() -> None:
    """Structural guard against the ``table_samples``/``metadata`` class
    of bug recurring.

    Every ``_FILENAME_TO_ARTEFACT`` entry in the router is handed
    straight to :func:`make_key`. If an artefact is added to the router
    map but not to ``cache.REPORT_ARTEFACTS``, that endpoint returns
    500 with ``unknown artefact: <name>`` — and because the SPA loads
    all artefacts in one ``Promise.all``, a single such 500 blanks the
    entire page.

    This test fails at CI time instead of at 3am in the browser.
    """
    from app.f2dq_engine.cache import ALL_ARTEFACTS, REPORT_ARTEFACTS
    from app.routers.f2dq import _FILENAME_TO_ARTEFACT

    router_artefacts = set(_FILENAME_TO_ARTEFACT.values())
    missing = router_artefacts - set(REPORT_ARTEFACTS)

    assert not missing, (
        "router maps artefacts that the cache cannot key "
        f"(missing from REPORT_ARTEFACTS): {sorted(missing)}. "
        "Each will 500 with 'unknown artefact' at runtime."
    )

    # The reverse direction is fine (the cache may hold artefacts the
    # router does not expose over HTTP, e.g. view_html) but every
    # cache artefact must still be a known key.
    assert set(REPORT_ARTEFACTS) <= set(ALL_ARTEFACTS)


def test_project_prefix_matches_all_artefacts() -> None:
    from app.f2dq_engine.cache import (
        ALL_ARTEFACTS,
        make_key,
        project_prefix,
    )

    prefix = project_prefix("carbid")
    for artefact in ALL_ARTEFACTS:
        assert make_key("carbid", artefact).startswith(prefix)


# ---------------------------------------------------------------------------
# L1 + L2 read/write semantics
# ---------------------------------------------------------------------------


def test_get_returns_none_on_cold_miss(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeRedis()
    cache = _patched_cache(monkeypatch, fake)
    assert cache.get_report("carbid", "overview") is None
    assert cache.stats.misses == 1
    assert cache.stats.hits == 0


def test_set_then_get_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeRedis()
    cache = _patched_cache(monkeypatch, fake)
    payload = {"tables": [{"table_name": "sales", "row_count": 42}]}
    cache.set_report("carbid", "overview", payload)
    # L1 should hit first.
    assert cache.get_report("carbid", "overview") == payload
    assert cache.stats.hits == 1
    assert cache.stats.misses == 0


def test_get_promotes_l2_hit_into_l1(monkeypatch: pytest.MonkeyPatch) -> None:
    """A direct L2 set (bypassing ``set_report``) is still served and
    populates the L1 wrapper for subsequent reads."""
    fake = FakeRedis()
    cache = _patched_cache(monkeypatch, fake)
    payload = {"tables": []}
    fake.set(
        "f2dq:v1:carbid:overview",
        json.dumps(payload).encode("utf-8"),
    )
    assert cache.get_report("carbid", "overview") == payload
    # L1 now has it — a second read should NOT hit L2.
    fake.pings = 0
    assert cache.get_report("carbid", "overview") == payload
    assert fake.pings == 0
    assert cache.stats.hits == 2
    assert cache.stats.misses == 0


def test_corrupt_l2_value_counts_as_miss(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeRedis()
    cache = _patched_cache(monkeypatch, fake)
    fake.set("f2dq:v1:carbid:overview", b"not-json")
    assert cache.get_report("carbid", "overview") is None
    assert cache.stats.misses == 1
    # And the corrupt entry was deleted so the next read is a clean miss.
    assert fake.get("f2dq:v1:carbid:overview") is None


# ---------------------------------------------------------------------------
# Invalidation
# ---------------------------------------------------------------------------


def test_invalidate_project_drops_every_artefact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeRedis()
    cache = _patched_cache(monkeypatch, fake)
    for artefact in ("overview", "alerts", "view_html"):
        cache.set_report("carbid", artefact, {"k": artefact})
        # Also seed L1.
        assert cache.get_report("carbid", artefact) == {"k": artefact}
    dropped = cache.invalidate_project("carbid")
    assert dropped == 3
    # Every artefact is gone in both tiers.
    for artefact in ("overview", "alerts", "view_html"):
        assert cache.get_report("carbid", artefact) is None
    assert cache.stats.invalidations == 1


def test_invalidate_only_targets_one_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeRedis()
    cache = _patched_cache(monkeypatch, fake)
    cache.set_report("carbid", "overview", {"who": "carbid"})
    cache.set_report("other", "overview", {"who": "other"})
    cache.invalidate_project("carbid")
    assert cache.get_report("carbid", "overview") is None
    assert cache.get_report("other", "overview") == {"who": "other"}


# ---------------------------------------------------------------------------
# Graceful degrade
# ---------------------------------------------------------------------------


def test_cache_down_returns_miss_without_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When ``V2DQ_CACHE_URL`` points at an unreachable host, every
    method must return a sentinel rather than raising."""
    from app.f2dq_engine import cache as cache_mod

    cache_mod.reset_cache()
    monkeypatch.setenv("V2DQ_CACHE_URL", "redis://nonexistent-host:65535/0")
    inst = cache_mod.get_cache()
    # Force the lazy connection to attempt and fail.
    inst._client = None  # type: ignore[assignment]

    # All four methods must NOT raise.
    assert inst.get_report("carbid", "overview") is None
    inst.set_report("carbid", "overview", {"x": 1})  # silent no-op
    assert inst.invalidate_project("carbid") == 0
    assert inst.ping() is False
    # Stats record the outage.
    assert inst.stats.errors >= 1
    assert inst.status_dict()["cache"] == "down"


def test_no_url_set_is_treated_as_l1_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dev box without ``V2DQ_CACHE_URL`` keeps the L1 wrapper."""
    from app.f2dq_engine import cache as cache_mod

    cache_mod.reset_cache()
    monkeypatch.delenv("V2DQ_CACHE_URL", raising=False)
    inst = cache_mod.get_cache()
    inst.set_report("carbid", "overview", {"l1": True})
    assert inst.get_report("carbid", "overview") == {"l1": True}
    assert inst.backend == "l1+cachetools"
    assert inst.url == ""


# ---------------------------------------------------------------------------
# End-to-end shape (without FastAPI): the read-through contract
# ---------------------------------------------------------------------------


def test_read_through_pattern_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Simulate the four-state read-through contract::

        cold read  -> MISS -> generate + write-through -> HIT
        manual regen -> invalidate -> next read MISS -> write-through -> HIT
        cache-down read -> MISS, but the generated payload still gets
        returned (the read function must NOT raise).
    """
    fake = FakeRedis()
    cache = _patched_cache(monkeypatch, fake)

    # 1) Cold read → MISS.
    assert cache.get_report("carbid", "overview") is None

    # 2) Generate + write-through.
    payload = {"tables": [{"table_name": "sales"}], "freshness": {}}
    cache.set_report("carbid", "overview", payload)

    # 3) Second read → HIT (from L1 or L2).
    assert cache.get_report("carbid", "overview") == payload

    # 4) Manual regen → invalidate.
    cache.invalidate_project("carbid")
    assert cache.get_report("carbid", "overview") is None

    # 5) Re-generate + write-through.
    payload2 = {"tables": [{"table_name": "sales"}], "freshness": {"v": 2}}
    cache.set_report("carbid", "overview", payload2)
    assert cache.get_report("carbid", "overview") == payload2

    # 6) Cache-down read: drop the L2 client and confirm we still get
    #    a MISS (not an exception). The L1 entry from step 5 still
    #    returns the value — that's the expected degrade path: L1
    #    keeps working even when L2 is unreachable.
    cache._client = None  # type: ignore[assignment]
    # Force a new L1 miss by invalidating the L1 too.
    cache.invalidate_project("carbid")
    # Without L1 OR L2 we get a clean miss.
    assert cache.get_report("carbid", "overview") is None
    assert cache.stats.errors >= 1


# ---------------------------------------------------------------------------
# Status endpoint shape
# ---------------------------------------------------------------------------


def test_status_dict_exposes_required_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeRedis()
    cache = _patched_cache(monkeypatch, fake)
    cache.set_report("carbid", "overview", {"x": 1})
    cache.get_report("carbid", "overview")  # HIT
    cache.get_report("carbid", "alerts")    # MISS
    blob = cache.status_dict()
    assert "cache" in blob
    assert blob["hits"] == 1
    assert blob["misses"] == 1
    assert blob["errors"] == 0
    assert blob["last_regen_at"] is None
    assert blob["last_regen_duration_seconds"] is None
    assert blob["backend"] == "l1+cachetools+l2+redis"
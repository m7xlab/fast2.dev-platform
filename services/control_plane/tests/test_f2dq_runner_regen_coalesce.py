"""Per-project regeneration coalescing.

Regression guard for the bug where two concurrent ``POST /api/f2dq/projects/<name>/regenerate``
calls (Run now from the picker + Run now on the detail page + cron tick + CI sync after
materialise) each submitted a fresh job to the runner's ``ThreadPoolExecutor``. With
``max_workers=2`` and no per-project dedup, two pipelines fired in parallel:

  * Two ``dbt deps`` + ``dbt parse`` runs.
  * Two f2dq engine invocations = 2 × (4 dbt run-operation banners + 1 docs-generate
    banner).
  * Two writes to ``/data/reports/<name>/*.json`` — last writer wins, so the
    SPA observer could see a half-written file or a stale one.

The fix: ``RegenerationRunner.regenerate()`` keeps an ``_inflight`` dict keyed by
project name; if a future is already in flight for that project, the new caller
gets back the **same** future. Single dbt pipeline per click, single state
transition in the SPA poller, coherent artefacts on disk.

This test mocks ``_run_blocking`` so we don't shell out to dbt — we only assert
the coalescing contract.
"""
from __future__ import annotations

import threading
from typing import Any
from unittest.mock import patch

import pytest

from app.services.quality.runner import (
    RegenerationRunner,
    RunStatus,
)


@pytest.fixture
def fresh_runner() -> RegenerationRunner:
    """A fresh runner per test (no module singleton bleed)."""
    return RegenerationRunner(max_workers=4)


def test_second_regenerate_returns_existing_future(fresh_runner: RegenerationRunner) -> None:
    """Concurrent regen on the same project coalesces — second call returns same Future."""
    started = threading.Event()
    proceed = threading.Event()
    call_count = {"n": 0}

    def slow_run_blocking(*args: Any, **kwargs: Any) -> RunStatus:
        call_count["n"] += 1
        started.set()
        proceed.wait(timeout=5)
        name = args[0] if args else kwargs.get("name", "?")
        return RunStatus(name=name, state="success", started_at=None, finished_at=None)

    with patch.object(fresh_runner, "_run_blocking", side_effect=slow_run_blocking):
        f1 = fresh_runner.regenerate("carbid_faker_sales", trigger="manual")
        # Wait until the first call has started so we know the inflight entry is set.
        assert started.wait(timeout=2), "first _run_blocking never started"

        f2 = fresh_runner.regenerate("carbid_faker_sales", trigger="manual")
        f3 = fresh_runner.regenerate("carbid_faker_sales", trigger="cron")

        # All three callers get the same Future object.
        assert f1 is f2 is f3, "concurrent regens must coalesce onto one Future"
        # Underlying engine is invoked exactly once.
        assert call_count["n"] == 1

        proceed.set()
        result = f1.result(timeout=2)
        assert result.state == "success"
        # After completion, the inflight slot is freed.
        assert "carbid_faker_sales" not in fresh_runner._inflight


def test_regenerate_starts_new_run_after_first_completes(
    fresh_runner: RegenerationRunner,
) -> None:
    """Once the first run finishes, the next regen call kicks a fresh pipeline."""
    call_count = {"n": 0}

    def fast_run_blocking(name: str, *_args: Any, **_kwargs: Any) -> RunStatus:
        call_count["n"] += 1
        return RunStatus(name=name, state="success", started_at=None, finished_at=None)

    with patch.object(fresh_runner, "_run_blocking", side_effect=fast_run_blocking):
        f1 = fresh_runner.regenerate("alpha", trigger="manual")
        r1 = f1.result(timeout=2)
        assert r1.state == "success"

        f2 = fresh_runner.regenerate("alpha", trigger="manual")
        r2 = f2.result(timeout=2)
        assert r2.state == "success"

        # Two distinct pipelines ran (the in-flight dict was freed after f1).
        assert call_count["n"] == 2
        assert f1 is not f2


def test_concurrent_regens_on_different_projects_do_not_block(
    fresh_runner: RegenerationRunner,
) -> None:
    """Coalesce is *per-project*. Different projects still run in parallel."""
    started_a = threading.Event()
    started_b = threading.Event()
    proceed = threading.Event()

    def run_blocking(name: str, *_args: Any, **_kwargs: Any) -> RunStatus:
        if name == "alpha":
            started_a.set()
        if name == "beta":
            started_b.set()
        proceed.wait(timeout=5)
        return RunStatus(name=name, state="success", started_at=None, finished_at=None)

    with patch.object(fresh_runner, "_run_blocking", side_effect=run_blocking):
        f_a = fresh_runner.regenerate("alpha", trigger="manual")
        f_b = fresh_runner.regenerate("beta", trigger="manual")
        assert started_a.wait(timeout=2)
        assert started_b.wait(timeout=2)
        # Different futures.
        assert f_a is not f_b
        proceed.set()
        f_a.result(timeout=2)
        f_b.result(timeout=2)

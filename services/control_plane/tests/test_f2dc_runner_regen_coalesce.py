"""f2dc per-project regeneration coalescing (CI trigger path).

The f2dq runner coalesces concurrent regenerations per project;
the f2dc runner did not — two ``POST /regenerate`` clicks or a fast CI
push burst could stack two dbt compiles + site builds for the same
project and overwrite ``/data/reports/<name>/f2dc/`` mid-flight.

``CatalogRegenerationRunner.regenerate()`` now keeps an ``_inflight``
dict keyed by project name: while a build is in flight the caller gets
back the **same** Future (the second ``trigger=`` is logged as a
piggy-back), so the engine fires once and the SPA poller sees a single
state transition.

The tests mock ``_run_blocking`` so no dbt subprocess is spawned — they
only assert the coalescing contract and that the CI trigger value is
recorded.
"""
from __future__ import annotations

import threading
from typing import Any
from unittest.mock import patch

import pytest

from app.services.catalog.runner import (
    BuildStatus,
    CatalogRegenerationRunner,
)


@pytest.fixture
def fresh_runner() -> CatalogRegenerationRunner:
    """A fresh runner per test (no module singleton bleed)."""
    return CatalogRegenerationRunner(max_workers=4)


def test_ci_regenerate_coalesces_onto_one_future(
    fresh_runner: CatalogRegenerationRunner,
) -> None:
    """A CI push burst coalesces: same Future, one build, trigger='ci'."""
    started = threading.Event()
    proceed = threading.Event()
    triggers: list[str] = []

    def slow_run_blocking(name: str, trigger: str, *args: Any, **kwargs: Any) -> BuildStatus:
        triggers.append(trigger)
        started.set()
        proceed.wait(timeout=5)
        return BuildStatus(name=name, state="success", trigger=trigger)

    with patch.object(fresh_runner, "_run_blocking", side_effect=slow_run_blocking):
        f1 = fresh_runner.regenerate("carbid_faker_sales", trigger="ci")
        assert started.wait(timeout=2), "first _run_blocking never started"

        # Second CI sync while the first build is still running.
        f2 = fresh_runner.regenerate("carbid_faker_sales", trigger="ci")

        assert f1 is f2, "concurrent f2dc builds must coalesce onto one Future"
        assert triggers == ["ci"], "the engine must fire exactly once"

        proceed.set()
        result = f1.result(timeout=2)
        assert result.state == "success"
        assert result.trigger == "ci"
        # The in-flight slot is freed once the future completes.
        assert "carbid_faker_sales" not in fresh_runner._inflight


def test_ci_regenerate_starts_fresh_run_after_completion(
    fresh_runner: CatalogRegenerationRunner,
) -> None:
    """Coalescing only holds while a run is in flight; the next CI sync
    after success starts a new build (so artifacts refresh again)."""
    calls = {"n": 0}

    def fast_run_blocking(name: str, trigger: str, *_a: Any, **_kw: Any) -> BuildStatus:
        calls["n"] += 1
        return BuildStatus(name=name, state="success", trigger=trigger)

    with patch.object(fresh_runner, "_run_blocking", side_effect=fast_run_blocking):
        f1 = fresh_runner.regenerate("alpha", trigger="ci")
        assert f1.result(timeout=2).state == "success"

        f2 = fresh_runner.regenerate("alpha", trigger="ci")
        assert f2.result(timeout=2).state == "success"

    assert calls["n"] == 2
    assert f1 is not f2


def test_ci_coalesce_is_per_project(
    fresh_runner: CatalogRegenerationRunner,
) -> None:
    """Different projects never piggy-back onto each other's build."""
    started_a = threading.Event()
    started_b = threading.Event()
    proceed = threading.Event()

    def run_blocking(name: str, trigger: str, *_a: Any, **_kw: Any) -> BuildStatus:
        if name == "alpha":
            started_a.set()
        if name == "beta":
            started_b.set()
        proceed.wait(timeout=5)
        return BuildStatus(name=name, state="success", trigger=trigger)

    with patch.object(fresh_runner, "_run_blocking", side_effect=run_blocking):
        f_a = fresh_runner.regenerate("alpha", trigger="ci")
        f_b = fresh_runner.regenerate("beta", trigger="ci")
        assert started_a.wait(timeout=2)
        assert started_b.wait(timeout=2)
        assert f_a is not f_b
        proceed.set()
        f_a.result(timeout=2)
        f_b.result(timeout=2)

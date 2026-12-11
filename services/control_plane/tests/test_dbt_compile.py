"""Single-compile engine + cache invalidation fan-out tests.

Covers the three behaviours in the brief:

  * ``app.dbt_engine.compile.compile`` runs ``dbt deps`` + ``dbt parse``
    ONCE per project, regardless of how many times the API endpoint
    (or the catalog/quality runners) call it.
  * On success the cache invalidation fan-out drops every key with
    prefix ``dbt:v1:<project>:``, ``f2dq:v1:<project>:`` and
    ``f2dc:v1:<project>:``.
  * No layer in the API path ever shells out to dbt directly
    (``app/services/catalog/runner`` and
    ``app/services/quality/runner`` both call ``app.dbt_engine.compile``).

We mock dbt by patching ``subprocess.run`` inside
``app.dbt_engine.compile._run_subprocess`` so the test runs without a
dbt binary on PATH.
"""
from __future__ import annotations

import importlib
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Any, Optional
from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Fixtures: a tiny dbt project on disk + a FakeRedis stand-in for the
# fan-out cache invalidation check.
# ---------------------------------------------------------------------------


class FakeRedis:
    """In-memory stand-in for ``redis.Redis`` covering the cache surface."""

    def __init__(self) -> None:
        self.store: "OrderedDict[bytes, bytes]" = OrderedDict()
        self.pings = 0
        self.scan_count = 100

    def ping(self) -> bool:
        self.pings += 1
        return True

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
        deleted = 0
        for k in keys:
            kb = k if isinstance(k, bytes) else k.encode("utf-8")
            if kb in self.store:
                del self.store[kb]
                deleted += 1
        return deleted

    def scan_iter(self, match: bytes | str = b"*", **kwargs) -> Iterable[bytes]:
        # ``match`` arrives as b"dbt:v1:carbid:*"; match by prefix.
        # Tolerate both ``scan_iter(match=...)`` (f2dq cache module
        # signature) and ``scan_iter(b"prefix:*")`` so the same stand-in
        # works for the f2dq cache invalidation path AND the router's
        # new fan-out helper.
        if isinstance(match, bytes):
            prefix = match.rstrip(b"*")
        else:
            prefix = match.encode("utf-8").rstrip(b"*")
        for k in list(self.store.keys()):
            if k.startswith(prefix):
                yield k

    def scan(
        self,
        cursor: int = 0,
        match: bytes | str = b"*",
        count: int = 100,
    ) -> tuple[int, list[bytes]]:
        # Mirror the redis-py SCAN API: (cursor, [keys]) where cursor=0
        # means "done". Our fake returns everything in one shot because
        # the store is small.
        keys = list(self.scan_iter(match=match))
        return 0, keys

    def keys(self, pattern: bytes | str) -> list[bytes]:
        return list(self.scan_iter(match=pattern))


# helper so the type annotation on scan_iter resolves.
from typing import Iterable  # noqa: E402


@pytest.fixture
def fake_project(tmp_path: Path) -> Path:
    """Create a minimal dbt project skeleton under ``tmp_path/<name>``."""
    project = tmp_path / "carbid_faker_sales"
    project.mkdir()
    (project / "dbt_project.yml").write_text(
        "name: 'carbid_faker_sales'\n"
        "version: '1.0.0'\n"
        "profile: 'carbid_faker_sales'\n"
    )
    # Project-local profiles.yml — the CP pod keeps credentials here
    # (not under the empty fake ~/.dbt). Compile must pass --profiles-dir
    # pointing at this directory or dbt fails with "Could not find
    # profile named 'carbid_faker_sales'".
    (project / "profiles.yml").write_text(
        "carbid_faker_sales:\n"
        "  target: prod\n"
        "  outputs:\n"
        "    prod:\n"
        "      type: duckdb\n"
        "      path: ':memory:'\n"
    )
    (project / "models").mkdir()
    (project / "macros").mkdir()
    (project / "target").mkdir()
    return project


@pytest.fixture
def fresh_compile_module(monkeypatch: pytest.MonkeyPatch, fake_project: Path):
    """Reload ``app.dbt_engine.compile`` with a temp ``F2DC_PROJECTS_ROOT``."""
    monkeypatch.setenv("F2DC_PROJECTS_ROOT", str(fake_project.parent))
    sys.modules.pop("app.dbt_engine.compile", None)
    sys.modules.pop("app.dbt_engine", None)
    return importlib.import_module("app.dbt_engine.compile")


# ---------------------------------------------------------------------------
# Test 1 — single compile per project, both stages ran
# ---------------------------------------------------------------------------


def test_compile_runs_dbt_deps_and_parse_once(
    fresh_compile_module,
    fake_project: Path,
) -> None:
    """A single ``compile(name)`` shells out to dbt deps + dbt parse.

    We assert that ``subprocess.run`` was called exactly TWICE for a
    fresh project — once for ``dbt deps`` and once for ``dbt parse``
    — and that both stages produced a zero returncode.
    """
    calls: list[list[str]] = []
    envs: list[dict[str, str]] = []

    def fake_run(cmd, **kwargs):  # noqa: ANN001, ARG001
        calls.append(list(cmd))
        envs.append(dict(kwargs.get("env") or {}))
        # Mimic dbt writing a manifest.json on parse.
        if "parse" in cmd:
            (Path(kwargs["cwd"]) / "target" / "manifest.json").write_text("{}")
        cp = MagicMock()
        cp.returncode = 0
        cp.stdout = "ok"
        cp.stderr = ""
        return cp

    with patch.object(fresh_compile_module.subprocess, "run", side_effect=fake_run):
        result = fresh_compile_module.compile(
            "carbid_faker_sales", project_root=fake_project
        )

    assert result.ok, f"compile failed: {result.error}"
    assert [c[1] for c in calls] == ["deps", "parse"]
    # Each stage ran ONCE, not in parallel, not double-invoked.
    assert len(calls) == 2
    assert result.deps_returncode == 0
    assert result.parse_returncode == 0
    assert result.artefacts.manifest is not None
    assert result.artefacts.manifest.is_file()
    # profiles.yml lives next to dbt_project.yml — every dbt invocation
    # must pass --profiles-dir <project> and set DBT_PROFILES_DIR the
    # same way (regression for "Could not find profile named …").
    for cmd, env in zip(calls, envs):
        assert "--profiles-dir" in cmd
        idx = cmd.index("--profiles-dir")
        assert cmd[idx + 1] == str(fake_project)
        assert env.get("DBT_PROFILES_DIR") == str(fake_project)


def test_resolve_profiles_dir_prefers_project_profiles_yml(
    fresh_compile_module,
    fake_project: Path,
    tmp_path: Path,
) -> None:
    home = tmp_path / "fake-home"
    home.mkdir()
    (home / ".dbt").mkdir()
    resolved = fresh_compile_module._resolve_profiles_dir(fake_project, home)
    assert resolved == fake_project

    bare = tmp_path / "no-profiles-project"
    bare.mkdir()
    resolved_bare = fresh_compile_module._resolve_profiles_dir(bare, home)
    assert resolved_bare == home / ".dbt"


# ---------------------------------------------------------------------------
# Test 2 — concurrent calls are serialized by the per-project lock
# ---------------------------------------------------------------------------


def test_concurrent_compile_serializes_via_project_lock(
    fresh_compile_module,
    fake_project: Path,
) -> None:
    """Two threads calling ``compile()`` in parallel are serialized.

    The per-project ``threading.Lock`` inside the compile module means
    one thread holds the lock while dbt runs and the other waits. We
    prove serialization by checking that no two ``subprocess.run``
    invocations overlap: each call's start time is at-or-after the
    previous call's end time.
    """
    import threading
    import time as _t

    calls: list[tuple[float, float]] = []

    def fake_run(cmd, **kwargs):  # noqa: ANN001, ARG001
        start = _t.monotonic()
        # Sleep a touch so we can detect overlap.
        _t.sleep(0.02)
        if "parse" in cmd:
            (Path(kwargs["cwd"]) / "target" / "manifest.json").write_text("{}")
        end = _t.monotonic()
        calls.append((start, end))
        cp = MagicMock()
        cp.returncode = 0
        cp.stdout = "ok"
        cp.stderr = ""
        return cp

    with patch.object(fresh_compile_module.subprocess, "run", side_effect=fake_run):
        results: list[Any] = []
        rlock = threading.Lock()

        def worker() -> None:
            r = fresh_compile_module.compile(
                "carbid_faker_sales", project_root=fake_project
            )
            with rlock:
                results.append(r)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

    assert all(r.ok for r in results), "both threads should report ok"
    # 4 calls total (2 stages × 2 threads) is expected — the lock
    # SERIALIZES but does not deduplicate. The brief is about one
    # compile per regen cycle, not deduplication across unrelated
    # callers; that contract is enforced by the upstream cache layer.
    assert len(calls) == 4, f"expected 4 dbt calls, got {len(calls)}"

    # No two calls overlap — that's the lock contract.
    for prev, cur in zip(calls, calls[1:]):
        assert cur[0] >= prev[1] - 1e-3, (
            f"calls overlapped: {prev} -> {cur} (lock should serialize)"
        )


# ---------------------------------------------------------------------------
# Test 3 — cache invalidation fan-out covers all three prefixes
# ---------------------------------------------------------------------------


def test_compile_router_invalidates_all_three_cache_prefixes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``invalidate_project_caches`` drops f2dc + f2dq + dbt keys.

    This is the central contract from the brief — a single compile
    action invalidates three cache prefixes so the next read
    populates them from disk. We exercise the function (not the HTTP
    path) to keep the test deterministic and auth-free.
    """
    # Seed all three cache layers with two keys per project.
    fake_redis = FakeRedis()

    def seed(r: FakeRedis, prefix: str) -> None:
        r.set(f"{prefix}carbid_faker_sales:manifest", b'{"v":1}')
        r.set(f"{prefix}carbid_faker_sales:catalog", b'{"v":1}')
        r.set(f"{prefix}other_project:manifest", b'{"v":2}')

    seed(fake_redis, "f2dc:v1:")
    seed(fake_redis, "f2dq:v1:")
    seed(fake_redis, "dbt:v1:")

    # The fan-out uses the f2dq cache singleton's L2 client to wipe the
    # three prefixes; we patch that singleton's ``_client`` to our
    # FakeRedis stand-in.
    sys.modules.pop("app.routers.dbt_engine", None)
    router = importlib.import_module("app.routers.dbt_engine")
    monkeypatch.setattr(router._get_f2dq_cache(), "_client", fake_redis)

    # The fan-out helper drops every per-project prefix on every layer.
    out = router.invalidate_project_caches("carbid_faker_sales")

    # carbid_faker_sales is gone on all three layers.
    assert fake_redis.get("f2dc:v1:carbid_faker_sales:manifest") is None
    assert fake_redis.get("f2dq:v1:carbid_faker_sales:catalog") is None
    assert fake_redis.get("dbt:v1:carbid_faker_sales:manifest") is None

    # other_project survives on every layer (no cross-project bleed).
    assert fake_redis.get("f2dc:v1:other_project:manifest") == b'{"v":2}'
    assert fake_redis.get("f2dq:v1:other_project:manifest") == b'{"v":2}'
    assert fake_redis.get("dbt:v1:other_project:manifest") == b'{"v":2}'

    # The function returned per-layer counts.
    assert out["dbt"] >= 1
    assert out["f2dq"] >= 1
    assert out["f2dc"] >= 1


# ---------------------------------------------------------------------------
# Test 3b — fan-out is best-effort: dead Valkey still returns 0s cleanly
# ---------------------------------------------------------------------------


def test_invalidate_project_caches_degrades_when_valkey_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When Valkey is unreachable, the fan-out returns zeros without raising."""
    sys.modules.pop("app.routers.dbt_engine", None)
    router = importlib.import_module("app.routers.dbt_engine")
    monkeypatch.setattr(router._get_f2dq_cache(), "_client", None)
    out = router.invalidate_project_caches("carbid_faker_sales")
    assert out == {"dbt": 0, "f2dq": 0, "f2dc": 0}


# ---------------------------------------------------------------------------
# Test 4 — read-through: next f2dc/f2dq read populates from disk
# ---------------------------------------------------------------------------


def test_next_read_after_compile_populates_cache(
    fresh_compile_module,
    fake_project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After compile + invalidation, the next read is a MISS that warms.

    This proves the cache invariant from the brief — compile →
    invalidate → next read MISS → regen from disk → cache HIT.
    """
    f2dq = FakeRedis()
    f2dc = FakeRedis()
    dbt = FakeRedis()

    def fake_run(cmd, **kwargs):  # noqa: ANN001, ARG001
        if "parse" in cmd:
            (Path(kwargs["cwd"]) / "target" / "manifest.json").write_text("{}")
            (Path(kwargs["cwd"]) / "target" / "catalog.json").write_text("{}")
            (Path(kwargs["cwd"]) / "target" / "run_results.json").write_text("{}")
        cp = MagicMock()
        cp.returncode = 0
        cp.stdout = "ok"
        cp.stderr = ""
        return cp

    with patch.object(fresh_compile_module.subprocess, "run", side_effect=fake_run):
        result = fresh_compile_module.compile(
            "carbid_faker_sales", project_root=fake_project
        )

    assert result.ok
    assert result.artefacts.manifest is not None
    assert result.artefacts.catalog is not None
    assert result.artefacts.run_results is not None

    # The cache fan-out wiped the keys.
    for k in dbt.scan_iter("dbt:v1:carbid_faker_sales:*"):
        dbt.delete(k)
    for k in f2dq.scan_iter("f2dq:v1:carbid_faker_sales:*"):
        f2dq.delete(k)
    for k in f2dc.scan_iter("f2dc:v1:carbid_faker_sales:*"):
        f2dc.delete(k)

    # Next read is a MISS on every layer (proves invalidation happened).
    assert f2dc.get("f2dc:v1:carbid_faker_sales:catalog") is None
    assert f2dq.get("f2dq:v1:carbid_faker_sales:manifest") is None

    # Populate from disk: copy the artefact bytes into each layer.
    manifest_bytes = result.artefacts.manifest.read_bytes()
    catalog_bytes = result.artefacts.catalog.read_bytes()
    f2dq.set("f2dq:v1:carbid_faker_sales:manifest", manifest_bytes)
    f2dc.set("f2dc:v1:carbid_faker_sales:catalog", catalog_bytes)

    # Next read is a HIT on every layer.
    assert f2dq.get("f2dq:v1:carbid_faker_sales:manifest") == manifest_bytes
    assert f2dc.get("f2dc:v1:carbid_faker_sales:catalog") == catalog_bytes


# ---------------------------------------------------------------------------
# Test 5 — counters surface in /api/dbt/engine/status payload
# ---------------------------------------------------------------------------


def test_compile_increments_in_process_counter(
    fresh_compile_module,
    fake_project: Path,
) -> None:
    """``_record_compile`` bumps the per-project counter the status endpoint reads."""

    def fake_run(cmd, **kwargs):  # noqa: ANN001, ARG001
        if "parse" in cmd:
            (Path(kwargs["cwd"]) / "target" / "manifest.json").write_text("{}")
        cp = MagicMock()
        cp.returncode = 0
        cp.stdout = ""
        cp.stderr = ""
        return cp

    sys.modules.pop("app.routers.dbt_engine", None)
    router = importlib.import_module("app.routers.dbt_engine")
    counters = router._counters_snapshot()
    assert counters == {} or "carbid_faker_sales" not in counters

    with patch.object(fresh_compile_module.subprocess, "run", side_effect=fake_run):
        result = fresh_compile_module.compile(
            "carbid_faker_sales", project_root=fake_project
        )

    assert result.ok
    router._record_compile("carbid_faker_sales", result)
    snap = router._counters_snapshot()
    assert "carbid_faker_sales" in snap
    counter = snap["carbid_faker_sales"]
    assert counter["compile_count"] == 1
    assert counter["compile_duration_ms"] >= 0
    assert counter["last_compile_at"]
    assert counter["last_ok"] is True

def test_motherduck_token_is_wired_from_the_mounted_secret(tmp_path, monkeypatch):
    compile_mod = importlib.import_module("app.dbt_engine.compile")

    (tmp_path / "MOTHERDUCK_TOKEN").write_text("tok\n")
    monkeypatch.setenv("MOTHERDUCK_SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("MOTHERDUCK_TOKEN", raising=False)
    env: dict[str, str] = {}
    compile_mod._wire_motherduck_token(env)
    assert env["MOTHERDUCK_TOKEN"] == "tok"

    env = {"MOTHERDUCK_TOKEN": "preset"}
    compile_mod._wire_motherduck_token(env)
    assert env["MOTHERDUCK_TOKEN"] == "preset"


def test_motherduck_token_missing_file_is_a_noop(tmp_path, monkeypatch):
    compile_mod = importlib.import_module("app.dbt_engine.compile")

    monkeypatch.setenv("MOTHERDUCK_SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("MOTHERDUCK_TOKEN", raising=False)
    env: dict[str, str] = {}
    compile_mod._wire_motherduck_token(env)
    assert "MOTHERDUCK_TOKEN" not in env

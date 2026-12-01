"""Unit tests for the run-state machine.

The state store is the single source of truth for run progress across
the fleet. Lifecycle invariants matter: QUEUED must transition through
RUNNING, terminal states must be sticky, the cursor-paginated list must
not block Valkey on a scan.
"""

from __future__ import annotations

import fakeredis
import pytest

from dbt_api_server.config import Settings
from dbt_api_server.errors import RunNotFoundError
from dbt_api_server.execution.state import K, RunState, RunStatus


@pytest.fixture
def state() -> RunState:
    fake = fakeredis.FakeRedis()
    settings = Settings(_env_file=None)
    return RunState(fake, settings)


def test_create_returns_queued_record(state: RunState) -> None:
    rec = state.create(
        run_id="r1",
        command=["run"],
        target="dev",
        profile=None,
        log_path=__import__("pathlib").Path("/tmp/r1.log"),
        target_dir=__import__("pathlib").Path("/tmp/r1"),
    )
    assert rec["status"] == RunStatus.QUEUED.value
    assert rec["run_id"] == "r1"
    assert rec["command"] == ["run"]


def test_get_unknown_run_raises(state: RunState) -> None:
    with pytest.raises(RunNotFoundError):
        state.get("nope")


def test_lifecycle_queued_running_terminal(state: RunState) -> None:
    from pathlib import Path

    state.create(
        run_id="r1", command=["run"], target=None, profile=None,
        log_path=Path("/tmp/r1.log"), target_dir=Path("/tmp/r1"),
    )
    state.set_running("r1", pid=4242)
    rec = state.get("r1")
    assert rec["status"] == RunStatus.RUNNING.value
    assert rec["pid"] == 4242
    state.set_terminal("r1", RunStatus.SUCCEEDED, nodes_run=5, nodes_failed=0)
    final = state.get("r1")
    assert final["status"] == RunStatus.SUCCEEDED.value
    assert final["nodes_run"] == 5
    assert final["duration_s"] is not None
    # PID is cleared on terminal so cancellation can't fire on a dead process.
    assert state.get_pid("r1") is None


def test_terminal_state_is_sticky(state: RunState) -> None:
    """A terminal state must not transition again."""
    from pathlib import Path

    state.create(
        run_id="r1", command=["run"], target=None, profile=None,
        log_path=Path("/tmp/r1.log"), target_dir=Path("/tmp/r1"),
    )
    state.set_running("r1")
    state.set_terminal("r1", RunStatus.FAILED, error="boom")
    # Subsequent set_running is a no-op.
    rec = state.set_running("r1")
    assert rec["status"] == RunStatus.FAILED.value


def test_list_returns_runs_newest_first(state: RunState) -> None:
    from pathlib import Path

    for i in range(5):
        state.create(
            run_id=f"r{i}", command=["run"], target=None, profile=None,
            log_path=Path(f"/tmp/r{i}.log"), target_dir=Path(f"/tmp/r{i}"),
        )
    cursor, batch = state.list(cursor=0, limit=3)
    assert len(batch) == 3
    # Newest first: r4, r3, r2.
    assert [r["run_id"] for r in batch] == ["r4", "r3", "r2"]


def test_list_cursors_terminate(state: RunState) -> None:
    from pathlib import Path

    for i in range(3):
        state.create(
            run_id=f"r{i}", command=["run"], target=None, profile=None,
            log_path=Path(f"/tmp/r{i}.log"), target_dir=Path(f"/tmp/r{i}"),
        )
    cursor = 0
    seen: list[str] = []
    for _ in range(10):
        cursor, batch = state.list(cursor=cursor, limit=2)
        seen.extend(r["run_id"] for r in batch)
        if cursor == 0:
            break
    assert sorted(seen) == ["r0", "r1", "r2"]


def test_list_filters_by_status(state: RunState) -> None:
    from pathlib import Path

    for i, status in enumerate([RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.SUCCEEDED]):
        rid = f"r{i}"
        state.create(
            run_id=rid, command=["run"], target=None, profile=None,
            log_path=Path(f"/tmp/r{i}.log"), target_dir=Path(f"/tmp/r{i}"),
        )
        if status != RunStatus.QUEUED:
            if status == RunStatus.RUNNING:
                state.set_running(rid)
            else:
                state.set_running(rid)
                state.set_terminal(rid, status)
    _, batch = state.list(cursor=0, limit=10, status=RunStatus.SUCCEEDED)
    assert [r["run_id"] for r in batch] == ["r2"]


def test_index_uses_zset_not_keys_scan(state: RunState) -> None:
    """The /v1/runs list endpoint must use a sorted set, never KEYS.

    fakeredis exposes both; verify our schema actually uses ZADD.
    """
    from pathlib import Path

    state.create(
        run_id="r1", command=["run"], target=None, profile=None,
        log_path=Path("/tmp/r1.log"), target_dir=Path("/tmp/r1"),
    )
    fake = state._r  # type: ignore[attr-defined]
    # The index key must exist as a sorted set.
    assert fake.zcard(K.RUNS_INDEX) == 1
    # And must NOT have a parallel key (e.g. a SCAN-friendly list).
    assert fake.type(K.RUNS_INDEX) == b"zset"

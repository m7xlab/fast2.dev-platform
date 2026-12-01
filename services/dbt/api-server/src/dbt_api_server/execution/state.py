"""Run state stored in Valkey, shared across API pods and workers."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from redis import Redis

from dbt_api_server.config import Settings
from dbt_api_server.errors import RunNotFoundError
from dbt_api_server.logging import get_logger

log = get_logger(__name__)


class RunStatus(StrEnum):
    """Lifecycle of a single dbt invocation."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    # Set when the API accepted a request but the worker never picked it up
    # (queue stalled, pod died, etc.). Lets clients distinguish "still
    # waiting" from "I will never know".
    LOST = "lost"


# Statuses that may still transition.
LIVE_STATUSES: frozenset[RunStatus] = frozenset({RunStatus.QUEUED, RunStatus.RUNNING})


# Redis key schema. Keep namespacing in a single constant so grep is honest.
class K:
    """Redis key names."""

    RUN = "dbt-api:run:{run_id}"
    # A second index so /v1/runs can list without scanning the keyspace.
    # Sorted by creation timestamp, rangeable, paginated.
    RUNS_INDEX = "dbt-api:runs"
    # Per-run subprocess PID for cancellation. Ephemeral.
    RUN_PID = "dbt-api:pid:{run_id}"
    # Global concurrency counter. INCR on dispatch, DECR on terminal.
    INFLIGHT = "dbt-api:inflight"
    # Idempotency lock: SET NX on a hashed client-supplied task_id.
    IDEMPOTENCY = "dbt-api:idem:{key}"


class RunState:
    """Single source of truth for a run, persisted in Valkey."""

    def __init__(self, client: Redis, settings: Settings) -> None:
        self._r = client
        self._settings = settings

    # --- read ---------------------------------------------------------------
    def get(self, run_id: str) -> dict[str, Any]:
        """Return the run record, raising RunNotFoundError if absent."""
        raw = self._r.get(K.RUN.format(run_id=run_id))
        if raw is None:
            raise RunNotFoundError(f"no run with id {run_id!r}", run_id=run_id)
        decoded: object = json.loads(raw)
        if not isinstance(decoded, dict):
            # Should never happen unless someone hand-edits Valkey.
            raise RunNotFoundError(f"corrupt run record for {run_id!r}", run_id=run_id)
        return decoded

    def list(
        self, *, cursor: int = 0, limit: int = 50, status: RunStatus | None = None
    ) -> tuple[int, list[dict[str, Any]]]:
        """Page through runs in reverse-creation order.

        Returns (next_cursor, records). Status filter is applied client-side
        because the index is sorted by creation time only. For the size of
        runs we expect (1k-10k active), this stays cheap.
        """
        # ZREVRANGE is O(log(N)+M) and avoids the KEYS-style scan that the
        # old /invocations endpoint used and which blocked Valkey.
        end = cursor + limit - 1
        ids: Sequence[bytes] = self._r.zrevrange(K.RUNS_INDEX, cursor, end)
        if not ids:
            return cursor, []
        records: list[dict[str, Any]] = []
        for raw_id in ids:
            run_id = raw_id.decode() if isinstance(raw_id, bytes) else str(raw_id)
            try:
                rec = self.get(run_id)
            except RunNotFoundError:
                continue
            if status is not None and rec.get("status") != status.value:
                continue
            records.append(rec)
        next_cursor = cursor + len(ids) if len(ids) == limit else 0
        return next_cursor, records

    def get_pid(self, run_id: str) -> int | None:
        """Subprocess PID for cancellation, if a worker has registered one."""
        raw = self._r.get(K.RUN_PID.format(run_id=run_id))
        if raw is None:
            return None
        try:
            return int(raw)
        except (ValueError, TypeError):
            return None

    # --- write --------------------------------------------------------------
    def create(
        self,
        *,
        run_id: str,
        command: Sequence[str],
        target: str | None,
        profile: str | None,
        log_path: Path,
        target_dir: Path,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Atomically register a new run in QUEUED state.

        Returns the freshly created record.
        """
        now = datetime.utcnow().isoformat() + "Z"
        record: dict[str, Any] = {
            "run_id": run_id,
            "status": RunStatus.QUEUED.value,
            "command": command,
            "created_at": now,
            "updated_at": now,
            "started_at": None,
            "finished_at": None,
            "duration_s": None,
            "target": target,
            "profile": profile,
            "log_path": str(log_path),
            "target_dir": str(target_dir),
            "error": None,
            "error_type": None,
            "nodes_run": None,
            "nodes_failed": None,
            "pid": None,
            "metadata": metadata or {},
        }
        # A pipeline so the run record and the index entry are written
        # together; a crash between them would leave a ghost index pointer.
        with self._r.pipeline(transaction=True) as pipe:
            pipe.set(
                K.RUN.format(run_id=run_id),
                json.dumps(record),
                ex=self._settings.result_ttl_s,
            )
            pipe.zadd(K.RUNS_INDEX, {run_id: datetime.utcnow().timestamp()})
            pipe.expire(K.RUNS_INDEX, self._settings.result_ttl_s * 2)
            pipe.execute()
        log.info("run created", run_id=run_id, command=command)
        return record

    def set_running(self, run_id: str, pid: int | None = None) -> dict[str, Any]:
        """Transition QUEUED -> RUNNING. Idempotent if already RUNNING."""
        rec = self.get(run_id)
        if rec["status"] in (
            RunStatus.SUCCEEDED.value,
            RunStatus.FAILED.value,
            RunStatus.CANCELLED.value,
        ):
            return rec
        now = datetime.utcnow().isoformat() + "Z"
        rec["status"] = RunStatus.RUNNING.value
        rec["started_at"] = rec.get("started_at") or now
        rec["updated_at"] = now
        if pid is not None:
            rec["pid"] = pid
        self._write(run_id, rec, run_pid=pid)
        return rec

    def set_terminal(
        self,
        run_id: str,
        status: RunStatus,
        *,
        error: str | None = None,
        error_type: str | None = None,
        nodes_run: int | None = None,
        nodes_failed: int | None = None,
    ) -> dict[str, Any]:
        """Move a run to SUCCEEDED, FAILED, CANCELLED, or LOST."""
        if status not in (
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.LOST,
        ):
            raise ValueError(f"not a terminal status: {status}")
        rec = self.get(run_id)
        rec["status"] = status.value
        rec["finished_at"] = datetime.utcnow().isoformat() + "Z"
        rec["updated_at"] = rec["finished_at"]
        rec["error"] = error
        rec["error_type"] = error_type
        rec["nodes_run"] = nodes_run
        rec["nodes_failed"] = nodes_failed
        if rec.get("started_at") and rec.get("finished_at"):
            try:
                started = datetime.fromisoformat(rec["started_at"].rstrip("Z"))
                finished = datetime.fromisoformat(rec["finished_at"].rstrip("Z"))
                rec["duration_s"] = (finished - started).total_seconds()
            except ValueError:
                rec["duration_s"] = None
        self._write(run_id, rec, clear_pid=True)
        return rec

    def _write(
        self,
        run_id: str,
        record: dict[str, Any],
        *,
        run_pid: int | None = None,
        clear_pid: bool = False,
    ) -> None:
        """Persist the run record and keep PID + index in lockstep."""
        with self._r.pipeline(transaction=True) as pipe:
            pipe.set(
                K.RUN.format(run_id=run_id),
                json.dumps(record),
                ex=self._settings.result_ttl_s,
            )
            if run_pid is not None:
                pipe.set(K.RUN_PID.format(run_id=run_id), run_pid, ex=24 * 60 * 60)
            if clear_pid:
                pipe.delete(K.RUN_PID.format(run_id=run_id))
            # Keep the index in sync with creation-time ordering. Only
            # creation affects score, so subsequent writes don't move runs.
            pipe.expire(K.RUNS_INDEX, self._settings.result_ttl_s * 2)
            pipe.execute()

"""v2 API: thin HTTP wrappers around `service.dispatch_run` and friends.

The actual business logic lives in `dbt_api_server.api.service` so the
legacy /invocations shim and the v2 routes can share idempotency, queue
capacity, and gate semantics.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from redis import Redis

from dbt_api_server.api.auth import require_basic_auth
from dbt_api_server.api.deps import get_gate, get_idem, get_redis, get_run_state
from dbt_api_server.api.errors_ import HttpError
from dbt_api_server.api.schemas import (
    CancelResponse,
    CreateRunRequest,
    CreateRunResponse,
    ListRunsResponse,
    LogsResponse,
    RunRecord,
)
from dbt_api_server.api.service import dispatch_run
from dbt_api_server.config import Settings, get_settings
from dbt_api_server.dbt import manifest as manifest_mod
from dbt_api_server.errors import ProjectError, RunNotFoundError
from dbt_api_server.execution.queue import (
    ConcurrencyGate,
    IdempotencyKey,
    queue_depth,
)
from dbt_api_server.execution.state import RunState, RunStatus
from dbt_api_server.logging import get_logger

router = APIRouter(prefix="/v1")
log = get_logger(__name__)


# --- runs --------------------------------------------------------------------


@router.post(
    "/runs",
    response_model=CreateRunResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_basic_auth)],
)
async def create_run(
    body: CreateRunRequest,
    settings: Annotated[Settings, Depends(get_settings)],
    state: Annotated[RunState, Depends(get_run_state)],
    gate: Annotated[ConcurrencyGate, Depends(get_gate)],
    idem: Annotated[IdempotencyKey, Depends(get_idem)],
    redis_client: Annotated[Redis, Depends(get_redis)],
) -> CreateRunResponse:
    """Accept a run, register it in QUEUED, dispatch to Celery."""
    if not manifest_mod.STORE.ready and not settings.manifest_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="manifest artifact not built; deploy the parse Job first",
        )
    try:
        rec = await dispatch_run(body, settings, state, gate, idem, redis_client)
    except HttpError as exc:
        headers = {"Retry-After": "10"} if exc.status_code == 429 else None
        raise HTTPException(
            status_code=exc.status_code, detail=exc.message, headers=headers
        ) from exc

    run_id = rec["run_id"]
    return CreateRunResponse(
        run_id=run_id,
        status=RunStatus(rec["status"]),
        created_at=rec["created_at"],
        status_url=f"/v1/runs/{run_id}",
        logs_url=f"/v1/runs/{run_id}/logs",
        cancel_url=f"/v1/runs/{run_id}/cancel",
    )


@router.get(
    "/runs/{run_id}",
    response_model=RunRecord,
    dependencies=[Depends(require_basic_auth)],
)
async def get_run(
    run_id: str,
    state: Annotated[RunState, Depends(get_run_state)],
) -> RunRecord:
    """Return the current state of a run."""
    rec = state.get(run_id)
    return RunRecord(**rec)


@router.get(
    "/runs",
    response_model=ListRunsResponse,
    dependencies=[Depends(require_basic_auth)],
)
async def list_runs(
    state: Annotated[RunState, Depends(get_run_state)],
    cursor: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=500),
    status_filter: RunStatus | None = Query(default=None, alias="status"),  # noqa: B008
) -> ListRunsResponse:
    """Page through runs, newest first."""
    next_cursor, records = state.list(cursor=cursor, limit=limit, status=status_filter)
    return ListRunsResponse(
        runs=[RunRecord(**r) for r in records],
        next_cursor=next_cursor,
        count=len(records),
    )


@router.get(
    "/runs/{run_id}/logs",
    response_model=LogsResponse,
    dependencies=[Depends(require_basic_auth)],
)
async def get_logs(
    run_id: str,
    state: Annotated[RunState, Depends(get_run_state)],
    cursor: int = Query(default=0, ge=0),
    # Cap the read so a runaway client cannot pull a 10GB log into memory.
    max_bytes: int = Query(default=64 * 1024, ge=1024, le=4 * 1024 * 1024),
) -> LogsResponse:
    """Read dbt.log for a run, starting at `cursor` bytes.

    The legacy `GET /invocations/{task_id}` returned the whole dbt.log on
    every poll. With 1000 concurrent runs each emitting 10-50MB of logs,
    the JSON would balloon. v2 clients poll with `?cursor=N` and only see
    the bytes that arrived since their last poll.
    """
    rec = state.get(run_id)
    log_path_str = rec.get("log_path") or ""
    # File I/O is blocking; do it in a thread so the event loop keeps
    # serving other clients (including other log polls) while we read.
    return await asyncio.to_thread(_read_log_window, run_id, Path(log_path_str), cursor, max_bytes)


def _read_log_window(run_id: str, log_path: Path, cursor: int, max_bytes: int) -> LogsResponse:
    """Read up to `max_bytes` of dbt.log starting at `cursor`. Pure function.

    Pulled out so the async handler can run it in a thread; the function
    is also independently testable.
    """
    if not log_path.is_file():
        return LogsResponse(
            run_id=run_id, size=0, returned=0, next_cursor=cursor, content="", truncated=False
        )
    size = log_path.stat().st_size
    if cursor >= size:
        return LogsResponse(
            run_id=run_id, size=size, returned=0, next_cursor=cursor, content="", truncated=False
        )
    truncated = (size - cursor) > max_bytes
    end = min(cursor + max_bytes, size)
    with log_path.open("rb") as fh:
        fh.seek(cursor)
        chunk = fh.read(end - cursor)
    return LogsResponse(
        run_id=run_id,
        size=size,
        returned=len(chunk),
        next_cursor=end,
        content=chunk.decode("utf-8", errors="replace"),
        truncated=truncated,
    )


@router.post(
    "/runs/{run_id}/cancel",
    response_model=CancelResponse,
    dependencies=[Depends(require_basic_auth)],
)
async def cancel_run(
    run_id: str,
    state: Annotated[RunState, Depends(get_run_state)],
) -> CancelResponse:
    """Best-effort cancellation. SIGINT to the dbt subprocess, then
    transition the run to CANCELLED.
    """
    try:
        rec = state.get(run_id)
    except RunNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc.message)) from exc
    if rec["status"] not in (RunStatus.QUEUED.value, RunStatus.RUNNING.value):
        return CancelResponse(run_id=run_id, cancelled=False, reason=rec["status"])

    pid = state.get_pid(run_id)
    if pid is not None:
        import os
        import signal
        from contextlib import suppress

        with suppress(ProcessLookupError):
            os.kill(pid, signal.SIGINT)
    state.set_terminal(
        run_id, RunStatus.CANCELLED, error="cancelled by API", error_type="Cancelled"
    )
    log.info("run cancelled", run_id=run_id, pid=pid)
    return CancelResponse(run_id=run_id, cancelled=True, reason="signalled" if pid else "no_pid")


# --- project -----------------------------------------------------------------


@router.post(
    "/project/refresh",
    dependencies=[Depends(require_basic_auth)],
)
async def refresh_project(
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, object]:
    """git pull + dbt deps + reparse + atomic manifest swap."""
    from dbt_api_server.dbt import project as project_mod

    try:
        info = await asyncio.to_thread(project_mod.refresh_project, settings)
    except ProjectError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=exc.message
        ) from exc
    new_info = await asyncio.to_thread(_reparse_and_swap, settings)
    return {**info, "manifest": new_info.as_dict()}


def _reparse_and_swap(settings: Settings) -> manifest_mod.ManifestInfo:
    from dbt_api_server.dbt import project as project_mod

    profiles_dir = project_mod.ensure_profiles_dir(settings)
    return manifest_mod.STORE.load_parsed(
        settings.dbt_project_path,
        profiles_dir=profiles_dir,
        profile=settings.dbt_profile,
        target=settings.dbt_target,
    )


# --- queue introspection -----------------------------------------------------


@router.get(
    "/queue/depth",
    dependencies=[Depends(require_basic_auth)],
)
async def get_queue_depth_endpoint(
    redis_client: Annotated[Redis, Depends(get_redis)],
    gate: Annotated[ConcurrencyGate, Depends(get_gate)],
) -> dict[str, object]:
    """Useful for operators debugging backpressure."""
    return {
        "broker_queue": queue_depth(redis_client, "dbt-api-celery"),
        "inflight": gate.inflight(),
        "ceiling": gate.ceiling,
    }

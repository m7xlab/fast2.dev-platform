"""Service layer shared by the v2 routes and the legacy /invocations shim.

The v2 route is a thin HTTP wrapper around `dispatch_run`; the legacy
shim is also a thin wrapper around the same function. Keeping the logic
in one place ensures that idempotency, queue capacity, and gate acquire
behave identically for both surfaces.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any
from uuid import uuid4

from redis import Redis

from dbt_api_server.api.schemas import CreateRunRequest
from dbt_api_server.config import Settings
from dbt_api_server.errors import QueueFullError, RunNotFoundError
from dbt_api_server.execution.queue import (
    ConcurrencyGate,
    IdempotencyKey,
    check_queue_capacity,
)
from dbt_api_server.execution.state import RunState, RunStatus
from dbt_api_server.logging import get_logger

log = get_logger(__name__)


async def dispatch_run(
    body: CreateRunRequest,
    settings: Settings,
    state: RunState,
    gate: ConcurrencyGate,
    idem: IdempotencyKey,
    redis_client: Redis,
) -> dict[str, Any]:
    """Validate, idempotency-check, capacity-check, register, dispatch.

    Returns the freshly created (or replayed) run record as a plain dict.
    Raises HTTPException-shaped errors (DbtApiError subclasses) on
    failure; the API layer maps those to status codes.
    """
    from dbt_api_server.api.errors_ import HttpError  # local to avoid cycles

    # Replay protection. If the same client task_id arrives twice
    # (Airflow retries, network blips), we return the existing run
    # rather than queuing a second dbt invocation that would mutate
    # state again.
    run_id: str
    if body.task_id:
        normalised = idem.normalise(body.task_id)
        existing = idem.claim(normalised, "")
        if existing and existing != "":
            # Reaped idempotency entry: the run record was GC'd. Fall
            # through to start a fresh one.
            with suppress(RunNotFoundError):
                return await asyncio.to_thread(state.get, existing)
        run_id = body.task_id
    else:
        run_id = str(uuid4())

    target_dir = settings.run_root / run_id
    log_path = target_dir / "dbt.log"
    rec = await asyncio.to_thread(
        state.create,
        run_id=run_id,
        command=body.command,
        target=settings.dbt_target,
        profile=settings.dbt_profile,
        log_path=log_path,
        target_dir=target_dir,
        metadata=body.metadata,
    )

    # Fleet-wide ceiling. Past it, extra workers just move the queue
    # and add cost; the warehouse is the real limit, not the pods.
    if not await asyncio.to_thread(gate.try_acquire):
        await asyncio.to_thread(
            state.set_terminal,
            run_id,
            RunStatus.FAILED,
            error="global concurrency ceiling reached; try again later",
            error_type="ConcurrencyLimit",
        )
        raise HttpError(429, "global concurrency ceiling reached", "concurrency_limit")

    # Broker queue depth cap. Past this, the queue grows faster than
    # workers drain it; refuse rather than accept unbounded work.
    try:
        await asyncio.to_thread(check_queue_capacity, redis_client, settings, "dbt-api-celery")
    except QueueFullError as exc:
        await asyncio.to_thread(gate.release)
        await asyncio.to_thread(
            state.set_terminal,
            run_id,
            RunStatus.FAILED,
            error=exc.message,
            error_type=exc.code,
        )
        raise HttpError(429, exc.message, exc.code) from exc

    # Dispatch. Worker releases the gate in a finally block, so a hung
    # worker is self-correcting once the per-run inflight TTL expires.
    try:
        from dbt_api_server.execution.tasks import invoke  # local: worker module

        invoke.apply_async(
            args=[run_id, body.command],
            kwargs={"idempotency_key": body.task_id} if body.task_id else {},
            task_id=run_id,
        )
    except Exception as exc:
        await asyncio.to_thread(gate.release)
        await asyncio.to_thread(
            state.set_terminal,
            run_id,
            RunStatus.FAILED,
            error=f"failed to dispatch to broker: {exc}",
            error_type="DispatchError",
        )
        log.exception("celery dispatch failed", run_id=run_id)
        raise HttpError(503, "failed to dispatch run to worker pool", "dispatch_error") from exc

    log.info("run accepted", run_id=run_id, command=body.command)
    return rec

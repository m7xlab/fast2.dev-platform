"""Legacy /invocations shim.

Keeps the current Airflow operator (`dbt_manifest_parser_api_operator.py`)
working without modification. Internally it maps onto the v2 service.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from dbt_api_server.api.auth import require_basic_auth
from dbt_api_server.api.deps import get_run_state
from dbt_api_server.api.errors_ import HttpError
from dbt_api_server.api.schemas import (
    CreateRunRequest,
    LegacyInvocationRequest,
    LegacyInvocationResponse,
    LegacyInvocationStatus,
)
from dbt_api_server.api.service import dispatch_run
from dbt_api_server.errors import RunNotFoundError
from dbt_api_server.execution.state import RunState, RunStatus
from dbt_api_server.logging import get_logger

router = APIRouter()
log = get_logger(__name__)


# The legacy operator keys `log_path` against whether the command
# contains --log-path; we keep the same convention.
_LOG_PATH_ARGS = "--log-path"

_LEGACY_STATE = {
    RunStatus.QUEUED: "PENDING",
    RunStatus.RUNNING: "STARTED",
    RunStatus.SUCCEEDED: "SUCCESS",
    RunStatus.FAILED: "FAILURE",
    RunStatus.CANCELLED: "FAILURE",
    RunStatus.LOST: "FAILURE",
}


def _has_log_path_arg(command: list[str]) -> bool:
    """Mirror of the old `dbt_worker/tasks.is_command_has_log_path`."""
    return any(_LOG_PATH_ARGS in item for item in command)


@router.post(
    "/invocations",
    response_model=LegacyInvocationResponse,
    dependencies=[Depends(require_basic_auth)],
)
async def legacy_create_invocation(
    body: LegacyInvocationRequest,
    request: Request,
) -> LegacyInvocationResponse:
    """Map the operator's POST onto the v2 dispatch path."""
    v2_body = CreateRunRequest(
        command=body.command,
        task_id=body.task_id,
        project_dir=body.project_dir,
        callback_url=body.callback_url,
        metadata={"legacy": True},
    )
    try:
        rec = await dispatch_run(
            v2_body,
            request.app.state.settings,
            request.app.state.run_state,
            request.app.state.gate,
            request.app.state.idem,
            request.app.state.redis,
        )
    except HttpError as exc:
        headers = {"Retry-After": "10"} if exc.status_code == 429 else None
        raise HTTPException(
            status_code=exc.status_code, detail=exc.message, headers=headers
        ) from exc

    log_path: str | None = None
    if not _has_log_path_arg(body.command):
        log_path = rec.get("log_path")

    return LegacyInvocationResponse(task_id=rec["run_id"], log_path=log_path)


@router.get(
    "/invocations/{task_id}",
    response_model=LegacyInvocationStatus,
    dependencies=[Depends(require_basic_auth)],
)
async def legacy_get_invocation(
    task_id: str,
    state: Annotated[RunState, Depends(get_run_state)],
) -> LegacyInvocationStatus:
    """Map v2 state onto the operator's expected strings. Includes the
    full dbt log on every response (matches the operator's hot-loop
    poll). This is the path that ballooned response sizes in the old
    code; we accept the cost only because the legacy operator is
    being retired.
    """
    try:
        rec = state.get(task_id)
    except RunNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc.message)) from exc

    log_content: str | None = None
    log_path = rec.get("log_path")
    if log_path:
        # File I/O is blocking; do it in a thread so the event loop keeps
        # serving other clients (including other legacy polls).
        log_content = await asyncio.to_thread(_read_legacy_log, Path(log_path))

    legacy_state = _LEGACY_STATE.get(RunStatus(rec["status"]), "FAILURE")
    return LegacyInvocationStatus(task_id=task_id, state=legacy_state, log_content=log_content)


def _read_legacy_log(p: Path) -> str | None:
    """Read the dbt.log file for the legacy operator. Returns None on miss."""
    if not p.is_file():
        return None
    try:
        return p.read_text(errors="replace")
    except OSError:
        return None

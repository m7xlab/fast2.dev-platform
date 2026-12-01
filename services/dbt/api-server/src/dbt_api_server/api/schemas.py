"""Pydantic v2 request/response models for the public HTTP surface."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from dbt_api_server.execution.state import RunStatus

# --- v2 ----------------------------------------------------------------------


class CreateRunRequest(BaseModel):
    """POST /v1/runs body.

    The Airflow operator currently passes `command` as a list of strings
    (e.g. `["--log-level-file", "info", "run", "--select", "model_a"]`)
    plus `task_id`, `project_dir`, and `callback_url`. We accept all four
    so the same payload works against both v1 and v2; v2 ignores
    `callback_url` because Celery's result backend covers it.
    """

    model_config = ConfigDict(extra="forbid")

    command: list[str] = Field(min_length=1)
    task_id: str | None = None
    project_dir: str | None = None
    callback_url: str | None = None
    # Free-form bag for tenant-specific metadata. Not interpreted by the
    # service, but persisted with the run and returned in /v1/runs/{id}.
    metadata: dict[str, Any] = Field(default_factory=dict)


class CreateRunResponse(BaseModel):
    """POST /v1/runs response, 202 Accepted."""

    run_id: str
    status: RunStatus
    created_at: datetime
    status_url: str
    logs_url: str
    cancel_url: str


class RunRecord(BaseModel):
    """GET /v1/runs/{id} response."""

    run_id: str
    status: RunStatus
    command: list[str]
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_s: float | None = None
    target: str | None = None
    profile: str | None = None
    log_path: str | None = None
    target_dir: str | None = None
    error: str | None = None
    error_type: str | None = None
    nodes_run: int | None = None
    nodes_failed: int | None = None
    pid: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ListRunsResponse(BaseModel):
    """GET /v1/runs response, cursor-paginated."""

    runs: list[RunRecord]
    next_cursor: int
    count: int


class LogsResponse(BaseModel):
    """GET /v1/runs/{id}/logs response."""

    run_id: str
    # File size in bytes at the time of the read. Clients use this to
    # detect whether the file has grown since their last poll.
    size: int
    # Number of bytes returned in `content`. With `?cursor=N`, content
    # starts at byte N.
    returned: int
    # Bytes consumed by this read; pass back as `?cursor=` for the next.
    next_cursor: int
    content: str
    truncated: bool


class CancelResponse(BaseModel):
    """POST /v1/runs/{id}/cancel response."""

    run_id: str
    cancelled: bool
    reason: str


# --- legacy /invocations shim ------------------------------------------------
#
# The current Airflow operator POSTs to /invocations and GETs
# /invocations/{task_id}. The body shape and response shape are different
# from v2. Keep this surface small and faithful; we will retire it once the
# operator is updated to call v2.


class LegacyInvocationRequest(BaseModel):
    """POST /invocations body, accepted verbatim from the Airflow operator.

    Matches the schema that the current operator sends:
    https://.../dbt_manifest_parser_api_operator.py#L72-L77

    `extra="ignore"` because Airflow may evolve to add fields, and a
    field rejection would silently break customer DAGs.
    """

    model_config = ConfigDict(extra="ignore")

    command: list[str]
    task_id: str
    project_dir: str | None = None
    callback_url: str | None = None


class LegacyInvocationResponse(BaseModel):
    """POST /invocations response, matched by the current operator."""

    task_id: str
    log_path: str | None = None


class LegacyInvocationStatus(BaseModel):
    """GET /invocations/{task_id} response, matched by the current operator."""

    task_id: str
    state: str
    log_content: str | None = None

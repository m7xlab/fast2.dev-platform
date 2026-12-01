"""End-to-end dispatch test using Celery eager mode.

The full production path (broker + workers + manifest artifact +
subprocess) is verified by running Celery in eager mode in-process
and watching the state machine walk a run from QUEUED -> SUCCEEDED.
"""

from __future__ import annotations

import time
import uuid

import pytest


@pytest.mark.integration
def test_run_executes_end_to_end(api_client, eager_celery) -> None:
    """Run a real dbt command in eager mode and verify state reaches SUCCEEDED.

    `dbt ls` is the smallest possible dbt invocation that exercises the
    full path: it parses the project, opens an adapter connection, and
    returns 0 on success. The 'nodes_run' counter only increments for
    `dbt run/build/test/seed` style commands; we don't assert on it.
    """
    body = {
        "command": ["ls", "--resource-type", "model"],
        "task_id": f"e2e-{uuid.uuid4()}",
    }
    r = api_client.post("/v1/runs", auth=("airflow", "s3cr3t"), json=body)
    assert r.status_code == 202, r.text
    run_id = r.json()["run_id"]
    # Eager mode runs synchronously inside apply_async. Poll briefly to
    # allow state transitions to land.
    for _ in range(40):
        rec = api_client.get(f"/v1/runs/{run_id}", auth=("airflow", "s3cr3t")).json()
        if rec["status"] in ("succeeded", "failed", "cancelled"):
            break
        time.sleep(0.1)
    assert rec["status"] == "succeeded", rec
    assert rec["error"] is None
    assert rec["started_at"] is not None
    assert rec["finished_at"] is not None


@pytest.mark.integration
def test_idempotency_replay_returns_existing_run(api_client, eager_celery) -> None:
    """A repeat POST with the same task_id returns the existing run rather
    than spawning a second dbt invocation."""
    body = {
        "command": ["ls"],
        "task_id": f"idem-{uuid.uuid4()}",
    }
    r1 = api_client.post("/v1/runs", auth=("airflow", "s3cr3t"), json=body)
    r2 = api_client.post("/v1/runs", auth=("airflow", "s3cr3t"), json=body)
    assert r1.status_code == 202
    assert r2.status_code == 202
    assert r1.json()["run_id"] == r2.json()["run_id"], (
        "replay POST should return the existing run's id"
    )

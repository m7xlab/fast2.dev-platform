"""Contract tests that replay real Airflow operator payloads.

The current Airflow operator (dbt_manifest_parser_api_operator.py)
posts a specific shape to /invocations and GETs /invocations/{id}.
The v2 service must accept that shape verbatim, and the legacy shim
must map it onto the same dispatch path the v2 API uses.

If pydantic v2 ever changes Optional-without-default behaviour, these
tests fail loudly. This is the canary.
"""

from __future__ import annotations

import pytest


@pytest.mark.integration
def test_legacy_post_invocations_matches_airflow_shape(
    api_client, permissive_gate
) -> None:
    """The shape the operator sends:
    { "command": [...], "task_id": "...", "project_dir": "...", "callback_url": "..." }
    """
    body = {
        "command": [
            "--log-level-file", "info",
            "run",
            "--select", "model_a",
        ],
        "task_id": "airflow-task-12345",
        "project_dir": "/data/dbt_projects/jaffle-shop",
    }
    # We don't have a broker, so dispatch will 503. The shape *parsing*
    # is what we care about — accept the payload, then 503 on dispatch.
    r = api_client.post("/invocations", auth=("airflow", "s3cr3t"), json=body)
    assert r.status_code in (200, 503), r.text
    if r.status_code == 503:
        # Make sure the failure is at dispatch (broker) not at parse.
        assert "failed to dispatch" in r.json().get("detail", "") or \
               "manifest" in r.json().get("detail", "")


@pytest.mark.integration
def test_legacy_post_drops_unknown_fields_gracefully(
    api_client,
) -> None:
    """Airflow may evolve to add fields; the contract must not break."""
    body = {
        "command": ["run"],
        "task_id": "x",
        # Forward-compat fields the operator might add later.
        "metadata_v2": {"future": True},
        "priority": "high",
    }
    r = api_client.post("/invocations", auth=("airflow", "s3cr3t"), json=body)
    # extra='forbid' on LegacyInvocationRequest would reject this; we use
    # 'ignore' to be Airflow-friendly.
    assert r.status_code in (200, 503)


@pytest.mark.integration
def test_v2_run_post_with_airflow_style_body(api_client) -> None:
    body = {
        "command": ["run", "--select", "model_a"],
        "task_id": "airflow-task-67890",
        "project_dir": "/data/dbt_projects/jaffle-shop",
        "callback_url": "https://airflow.example/callback",
        "metadata": {"dag_id": "my_dag", "run_id": "scheduled__2024_01_01"},
    }
    r = api_client.post("/v1/runs", auth=("airflow", "s3cr3t"), json=body)
    assert r.status_code in (202, 503), r.text


@pytest.mark.integration
def test_pydantic_v2_optional_field_does_not_become_required(api_client) -> None:
    """Regression guard for pydantic v1 -> v2 migration.

    v2 makes `Optional[X]` with no default REQUIRED. Our schemas are
    hand-written with `= None` to avoid that — this test fails the
    moment anyone removes the default.
    """
    body = {"command": ["run", "--select", "model_a"]}  # no task_id, no project_dir
    r = api_client.post("/v1/runs", auth=("airflow", "s3cr3t"), json=body)
    # 202 is the happy path; 422 means pydantic v2 turned an Optional into
    # required; 503 means dispatch failed and we still parsed the body.
    assert r.status_code in (202, 503), f"got {r.status_code} {r.text}"


@pytest.mark.integration
def test_auth_rejects_missing_credentials(api_client) -> None:
    r = api_client.get("/v1/runs")
    assert r.status_code == 401
    assert "WWW-Authenticate" in r.headers


@pytest.mark.integration
def test_auth_rejects_wrong_password(api_client) -> None:
    r = api_client.get("/v1/runs", auth=("airflow", "WRONG"))
    assert r.status_code == 401


@pytest.mark.integration
def test_health_endpoints_distinct(api_client) -> None:
    """Three distinct health probes; old chart used one for both liveness
    and readiness which got busy pods killed."""
    assert api_client.get("/health/live").status_code == 200
    assert api_client.get("/health/ready").status_code == 200
    assert api_client.get("/health/startup").status_code == 200


@pytest.mark.integration
def test_metrics_endpoint_exposes_prometheus_format(api_client) -> None:
    r = api_client.get("/metrics")
    assert r.status_code == 200
    assert "text/plain" in r.headers.get("content-type", "")
    body = r.text
    # Custom metrics must be defined even before any traffic.
    assert "dbt_api_inflight" in body
    assert "dbt_api_queue_depth" in body
    assert "dbt_api_runs_created_total" in body

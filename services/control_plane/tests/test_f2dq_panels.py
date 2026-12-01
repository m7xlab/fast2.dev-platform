"""f2dq themed view panel rendering tests.

The view endpoint at ``/api/f2dq/projects/{name}/view`` renders themed
HTML from the engine's eight JSON artefacts. These tests pin down the
panel rendering contract:

  * Header card carries project name + last-run + KPI tiles.
  * Overview panel — top tables from ``overview.json::tables``.
  * Monitored KPI tiles — aggregate row count + freshness median.
  * Alerts panel — top N from ``alerts.json::alerts``.
  * Schema-drift panel — diff rows from ``schema_changes.json``.
  * Tests panel — list from ``tests_history.json``.
  * Table-samples panel — sample rows from ``table_samples.json``.
  * Engine-info panel — engine + manifest_ok from ``metadata.json``.
  * Empty-state — when no artefacts exist, a "Run a regen to populate"
    button is rendered pointing at ``/api/f2dq/projects/{name}/generate``.

No FastAPI / HTTP plumbing: we exercise the renderer directly so the
tests stay sub-second and don't need the dev-dependency ``app`` env
vars (the conftest sets them, but the renderer itself is pure-Python).
"""
from __future__ import annotations

from typing import Any, Mapping

from app.services.shared import render as render_mod


def _payload(**kwargs: Any) -> Mapping[str, Any]:
    """Tiny convenience for building Mapping literals in tests."""
    return kwargs


def test_header_carries_project_meta_and_kpi_tiles() -> None:
    html = render_mod.render_f2dq_page(
        project_name="carbid_faker_sales",
        project_path="/data/projects/carbid_faker_sales",
        last_run_at="2026-10-06T18:06:09.819208+00:00",
        last_status="success",
        last_error=None,
        overview=_payload(tables=[], alerts=[], schema_drifts=0),
        monitored=_payload(monitored=[], tables=[]),
    )
    body = html.lower()
    assert "carbid_faker_sales" in body
    assert "last run" in body
    assert "tables monitored" in body
    assert "alerts" in body
    assert "schema drifts" in body


def test_empty_state_renders_regen_button_when_no_artefacts() -> None:
    html = render_mod.render_f2dq_page(
        project_name="anyproject",
        project_path="/data/projects/anyproject",
        last_run_at=None,
        last_status="never",
        last_error=None,
        regen_url="/api/f2dq/projects/anyproject/generate",
    )
    body = html.lower()
    assert "no overview yet" in body
    assert "run a regen to populate" in body
    # The button's href points at the manual-regen endpoint.
    assert "anyproject/generate" in body


def test_overview_panel_renders_top_tables() -> None:
    overview = _payload(
        tables=[
            {
                "table_name": "sales",
                "status": "ok",
                "freshness_score": 0.95,
                "last_run_time": "2026-10-06T18:06:09+00:00",
                "row_count": 54321,
            },
            {
                "table_name": "cars",
                "status": "warn",
                "freshness_score": 0.4,
                "last_run_time": "2026-10-06T18:00:00+00:00",
                "row_count": 1234,
            },
        ],
        alerts=[],
        schema_drifts=0,
    )
    html = render_mod.render_f2dq_page(
        project_name="carbid_faker_sales",
        project_path="/data/projects/carbid_faker_sales",
        last_run_at="2026-10-06T18:06:09+00:00",
        last_status="success",
        last_error=None,
        overview=overview,
    )
    body = html.lower()
    assert "overview — tables" in body
    # Both table names are visible.
    assert "sales" in body
    assert "cars" in body


def test_monitored_kpi_tiles_render_aggregates() -> None:
    monitored = _payload(
        monitored=[
            {
                "table": "sales",
                "row_count": 54321,
                "freshness_score": 0.95,
                "freshness": 600,
            },
            {
                "table": "cars",
                "row_count": 1234,
                "freshness_score": 0.4,
                "freshness": 7200,
            },
        ],
        tables=[],
    )
    html = render_mod.render_f2dq_page(
        project_name="anyproject",
        project_path="/data/projects/anyproject",
        last_run_at=None,
        last_status="success",
        last_error=None,
        monitored=monitored,
    )
    body = html.lower()
    assert "monitored — kpi tiles" in body
    assert "rows (total)" in body
    # 54321 + 1234 = 55555 — should appear as the row total.
    assert "55,555" in body or "55555" in body
    assert "freshness median" in body


def test_alerts_panel_renders_top_alerts() -> None:
    alerts = _payload(
        alerts=[
            {
                "table": "sales",
                "severity": "warn",
                "description": "freshness below threshold",
                "time": "2026-10-06T18:06:09+00:00",
            },
            {
                "table": "cars",
                "severity": "high",
                "description": "row_count dropped",
                "time": "2026-10-06T18:00:00+00:00",
            },
        ]
    )
    html = render_mod.render_f2dq_page(
        project_name="anyproject",
        project_path="/data/projects/anyproject",
        last_run_at=None,
        last_status="success",
        last_error=None,
        alerts=alerts,
    )
    body = html.lower()
    assert "alerts" in body
    assert "freshness below threshold" in body
    assert "row_count dropped" in body


def test_schema_drift_panel_renders_diff_rows() -> None:
    schema_changes = _payload(
        schema_changes=[
            {
                "table": "sales",
                "column": "profit",
                "change_type": "added",
                "data_type": "numeric",
                "old_data_type": None,
            },
            {
                "table": "sales",
                "column": "old_id",
                "change_type": "removed",
                "data_type": None,
                "old_data_type": "int64",
            },
        ]
    )
    html = render_mod.render_f2dq_page(
        project_name="anyproject",
        project_path="/data/projects/anyproject",
        last_run_at=None,
        last_status="success",
        last_error=None,
        schema_changes=schema_changes,
    )
    body = html.lower()
    assert "schema drift" in body
    assert "profit" in body
    assert "old_id" in body
    assert "1 change" in body or "2 change" in body


def test_tests_panel_renders_test_list() -> None:
    tests = _payload(
        tests=[
            {
                "name": "accepted_values_sales___gender",
                "model": "sales",
                "column_name": "gender",
                "status": "pass",
                "last_run_time": "2026-10-06T18:06:09+00:00",
            },
            {
                "name": "not_null_cars_vin",
                "model": "cars",
                "column_name": "vin",
                "status": "fail",
                "last_run_time": "2026-10-06T18:06:09+00:00",
            },
        ]
    )
    html = render_mod.render_f2dq_page(
        project_name="anyproject",
        project_path="/data/projects/anyproject",
        last_run_at=None,
        last_status="success",
        last_error=None,
        tests_history=tests,
    )
    body = html.lower()
    assert "tests" in body
    assert "accepted_values_sales___gender" in body
    assert "not_null_cars_vin" in body


def test_table_samples_panel_renders_sample_rows() -> None:
    samples = _payload(
        samples=[
            {
                "table": "sales",
                "rows": [
                    {"id": 1, "amount": 100.0, "currency": "EUR"},
                    {"id": 2, "amount": 200.0, "currency": "USD"},
                ],
            },
        ]
    )
    html = render_mod.render_f2dq_page(
        project_name="anyproject",
        project_path="/data/projects/anyproject",
        last_run_at=None,
        last_status="success",
        last_error=None,
        table_samples=samples,
    )
    body = html.lower()
    assert "table samples" in body
    assert "sales" in body
    # Sample field values appear (truncated to 40 chars).
    assert "amount=100" in body


def test_metadata_panel_renders_engine_info() -> None:
    metadata = _payload(
        engine="fast2dev_f2dq",
        f2dq_version="1.0",
        project="carbid_faker_sales",
        project_dir="/data/projects/carbid_faker_sales",
        generated_at="2026-10-06T18:06:09+00:00",
        duration_seconds=0.005985,
        manifest_models=0,
        manifest_tests=0,
        manifest_ok=False,
        manifest_error="manifest.json not found under target/",
    )
    html = render_mod.render_f2dq_page(
        project_name="carbid_faker_sales",
        project_path="/data/projects/carbid_faker_sales",
        last_run_at=None,
        last_status="success",
        last_error=None,
        metadata=metadata,
    )
    body = html.lower()
    assert "engine" in body
    assert "fast2dev_f2dq" in body
    # manifest error surfaces when manifest_ok is False
    assert "manifest.json not found" in body


def test_branding_audit_for_full_render() -> None:
    """Sanity: the themed f2dq page never carries upstream strings."""
    html = render_mod.render_f2dq_page(
        project_name="anyproject",
        project_path="/data/projects/anyproject",
        last_run_at=None,
        last_status="success",
        last_error=None,
        overview=_payload(tables=[{"table_name": "x"}], alerts=[]),
        monitored=_payload(monitored=[{"table": "x", "row_count": 1}]),
        schema_changes=_payload(schema_changes=[]),
        alerts=_payload(alerts=[]),
        tests_history=_payload(tests=[{"name": "t", "model": "x", "status": "pass"}]),
        table_samples=_payload(samples=[]),
        metadata=_payload(engine="fast2dev_f2dq", f2dq_version="1.0"),
    )
    body = html.lower()
    for bad in (
        "dbdocs",
        "segment.io",
        "powered by",
        "getdbt.com",
    ):
        assert bad not in body, f"themed view leaked {bad!r}"
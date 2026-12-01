"""F5 — tables_index.json server-side aggregation.

The SPA's TablesPage reads ``/api/f2dq/projects/{name}/tables_index``
to render a 200-model project from a single ~30 KB fetch. This test
pins the shape of that file and the join logic that produces it.

Run:
    pytest tests/test_f2dq_tables_index.py -v
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.f2dq_engine.generate import _write_tables_index


def _write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_tables_index_aggregates_one_row_per_model(tmp_path: Path) -> None:
    """Three models with mixed signals should produce three rows."""
    reports = tmp_path / "reports"
    f2dq = reports / "f2dq"
    _write(
        f2dq / "overview.json",
        [
            {"type": "metric", "table_name": "sales", "data": "{}"},
            {"type": "metric", "table_name": "sales", "data": "{}"},
            {"type": "alert", "table_name": "sales", "data": '{"z_score_value": "3.1"}'},
            {"type": "metric", "table_name": "cars", "data": "{}"},
            {"type": "schema_change", "table_name": "cars", "data": "{}"},
            {"type": "metric", "table_name": "orders", "data": "{}"},
        ],
    )
    _write(
        f2dq / "tests_history.json",
        [
            {"table_name": "sales", "status": "pass"},
            {"table_name": "sales", "status": "fail"},
            {"table_name": "cars", "status": "pass"},
            {"table_name": "orders", "status": "pass"},
        ],
    )
    _write(f2dq / "schema_changes.json", [])
    _write(f2dq / "alerts.json", [])

    _write_tables_index(
        reports_dir=reports,
        overview_path=f2dq / "overview.json",
        tests_path=f2dq / "tests_history.json",
        schema_path=f2dq / "schema_changes.json",
        alerts_path=f2dq / "alerts.json",
    )
    out = reports / "tables_index.json"
    assert out.is_file()
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert set(payload.keys()) == {"tables", "generated_at", "version"}
    assert len(payload["tables"]) == 3
    by_table = {r["table"]: r for r in payload["tables"]}
    assert by_table["sales"]["metric_count"] == 2
    assert by_table["sales"]["alert_count"] == 1
    assert by_table["sales"]["anomaly_count"] == 1
    assert by_table["sales"]["failed_test_count"] == 1
    # sales has 1 failed test → fail
    assert by_table["sales"]["status"] == "fail"
    # cars has 1 alert from the schema_change row + pass tests
    assert by_table["cars"]["schema_change_count"] == 1
    assert by_table["cars"]["status"] == "ok"
    # orders has only metrics and pass tests
    assert by_table["orders"]["status"] == "ok"
    assert by_table["orders"]["metric_count"] == 1


def test_tables_index_handles_missing_source_files(tmp_path: Path) -> None:
    """Best-effort: missing files produce empty rows, not a crash."""
    reports = tmp_path / "reports"
    reports.mkdir(parents=True)
    _write_tables_index(
        reports_dir=reports,
        overview_path=reports / "missing-overview.json",
        tests_path=reports / "missing-tests.json",
        schema_path=reports / "missing-schema.json",
        alerts_path=reports / "missing-alerts.json",
    )
    out = reports / "tables_index.json"
    assert out.is_file()
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["tables"] == []


def test_tables_index_unwraps_dict_wrapped_artefacts(tmp_path: Path) -> None:
    """``schema_changes.json`` is sometimes wrapped under a key."""
    reports = tmp_path / "reports"
    f2dq = reports / "f2dq"
    _write(f2dq / "overview.json", [])
    _write(f2dq / "tests_history.json", [])
    _write(
        f2dq / "schema_changes.json",
        {
            "schema_changes": [
                {"table_name": "sales", "operation": "added"},
            ],
        },
    )
    _write(f2dq / "alerts.json", [])

    _write_tables_index(
        reports_dir=reports,
        overview_path=f2dq / "overview.json",
        tests_path=f2dq / "tests_history.json",
        schema_path=f2dq / "schema_changes.json",
        alerts_path=f2dq / "alerts.json",
    )
    payload = json.loads((reports / "tables_index.json").read_text(encoding="utf-8"))
    assert len(payload["tables"]) == 1
    assert payload["tables"][0]["table"] == "sales"
    assert payload["tables"][0]["schema_change_count"] == 1


def test_tables_index_real_export_shapes(tmp_path: Path) -> None:
    """Quoted overview names and unquoted alert names land on one row;
    column ``schema`` snapshots are not schema changes; alerts are not
    double-counted from overview + alerts.json."""
    reports = tmp_path / "reports"
    f2dq = reports / "f2dq"
    q = "`p`.`d`.`orders`"
    _write(
        f2dq / "overview.json",
        [
            {"type": "metric", "table_name": q, "data": "{}"},
            {"type": "schema", "table_name": q, "column_name": "a", "data": "{}"},
            {"type": "schema", "table_name": q, "column_name": "b", "data": "{}"},
            {"type": "schema_change", "table_name": q, "data": "{}"},
            {"type": "anomaly", "table_name": q, "data": '{"z_score_value": "4"}'},
            {"type": "alert", "table_name": "p.d.orders", "data": '{"type": "anomaly"}'},
        ],
    )
    _write(f2dq / "tests_history.json", [])
    _write(f2dq / "schema_changes.json", [{"table_name": q}])
    _write(f2dq / "alerts.json", [{"type": "anomaly", "model": "p.d.orders"}])
    _write_tables_index(
        reports_dir=reports,
        overview_path=f2dq / "overview.json",
        tests_path=f2dq / "tests_history.json",
        schema_path=f2dq / "schema_changes.json",
        alerts_path=f2dq / "alerts.json",
    )
    payload = json.loads((reports / "tables_index.json").read_text(encoding="utf-8"))
    assert [r["table"] for r in payload["tables"]] == ["p.d.orders"]
    row = payload["tables"][0]
    assert row["schema_change_count"] == 1
    assert row["anomaly_count"] == 1
    assert row["alert_count"] == 1

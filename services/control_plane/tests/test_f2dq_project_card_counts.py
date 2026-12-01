"""ProjectCard alert / drift / test counts must reflect live artefact shapes.

Live f2dq exports use flat lists for alerts.json / tests_history.json /
overview.json — the registry previously only counted dict-wrapped shapes
and always returned 0 for ProjectCard.
"""
from __future__ import annotations

import json
from pathlib import Path

from app.services.quality import registry as reg


def test_count_alerts_flat_list() -> None:
    assert reg._count_alerts([{"type": "anomaly"}, {"type": "schema_change"}]) == 2
    assert reg._count_alerts({"anomaly": [1, 2], "schema_change": [3]}) == 3
    assert reg._count_alerts(None) == 0


def test_count_tests_flat_list() -> None:
    assert reg._count_tests([]) == 0
    assert reg._count_tests([{"test_name": "a"}, {"test_name": "b"}]) == 2
    assert reg._count_tests({"a": [1], "b": [2, 3]}) == 3


def test_count_tests_dedupes_runs() -> None:
    rows = [
        {"test_name": "a", "table_name": "t", "column_name": "c", "run_at": "1"},
        {"test_name": "a", "table_name": "t", "column_name": "c", "run_at": "2"},
        {"test_name": "a", "table_name": "t", "column_name": "d", "run_at": "1"},
        {"test_name": "b", "table_name": None, "column_name": None, "run_at": "1"},
    ]
    assert reg._count_tests(rows) == 3


def test_count_schema_drift_from_overview_list(tmp_path: Path, monkeypatch) -> None:
    reports_root = tmp_path / "reports"
    project = "carbid_faker_sales"
    proj_dir = reports_root / project
    proj_dir.mkdir(parents=True)
    (proj_dir / "alerts.json").write_text(
        json.dumps(
            [
                {"type": "anomaly", "model": "a"},
                {"type": "anomaly", "model": "b"},
                {"type": "schema_change", "model": "c"},
            ]
        ),
        encoding="utf-8",
    )
    (proj_dir / "overview.json").write_text(
        json.dumps(
            [
                {"type": "anomaly", "table_name": "t1"},
                {"type": "schema_change", "table_name": "t2"},
                {"type": "metric", "table_name": "t1"},
            ]
        ),
        encoding="utf-8",
    )
    (proj_dir / "monitored.json").write_text("[]", encoding="utf-8")
    (proj_dir / "tests_history.json").write_text("[]", encoding="utf-8")
    (proj_dir / "tables_index.json").write_text(
        json.dumps(
            {
                "tables": [
                    {"table": "t1", "schema_change_count": 27},
                    {"table": "t2", "schema_change_count": 5},
                ]
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(reg, "REPORTS_ROOT", reports_root)
    # List/meta path: summary files only (never overview / manifest).
    reports = reg._load_reports(project, files=reg.SUMMARY_REPORT_FILES)
    assert "overview.json" not in reports
    assert reg._count_alerts(reports.get("alerts.json")) == 3
    assert reg._count_tests(reports.get("tests_history.json")) == 0
    # Prefer cheap tables_index sum (32) over loading multi-MB overview.
    assert reg._count_schema_drift_from_reports(reports) == 32

    # If a caller already loaded overview, still prefer tables_index first.
    full = reg._load_reports(project)
    assert reg._count_schema_drift_from_reports(full) == 32


def test_count_open_alerts_uses_latest_test_runs() -> None:
    alerts = [
        {"type": "anomaly"},
        {"type": "schema_change"},
        {"type": "test", "message": "Test a failed."},
        {"type": "test", "message": "Test a failed."},
    ]
    tests = [
        {"test_name": "a", "status": "Fail", "run_at": "2"},
        {"test_name": "a", "status": "Fail", "run_at": "1"},
        {"test_name": "b", "status": "Warn", "run_at": "2"},
        {"test_name": "c", "status": "Fail", "run_at": "1"},
        {"test_name": "c", "status": "Pass", "run_at": "2"},
    ]
    assert reg._count_open_alerts(alerts, tests) == 4
    assert reg._count_open_alerts(alerts, []) == 4
    assert reg._count_open_alerts(alerts, None) == 4

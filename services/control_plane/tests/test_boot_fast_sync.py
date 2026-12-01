"""Boot-time sync must stay cheap; metrics land via background refresh.

Regression guards for the 500-project startup scale-up:

* ``sync_with_filesystem()`` — the ``lifespan()`` reconciliation — must
  do cheap filesystem work ONLY (enumerate ``/data/projects``, upsert
  rows, tombstone/purge removed dirs). It must never parse
  ``manifest.json`` (tens of MB per project) or the f2dq report
  JSONs, and never walk the site tree for sizes.
* The expensive per-project metrics are computed by the post-boot
  background refresh (``ProjectRegistry.refresh_all_metrics`` /
  ``CatalogRegistry.refresh_all_metrics``) which fills the DB metric
  columns the list/detail endpoints serve.
* The LIST request path serves the stored DB columns — no JSON reads —
  so a request can never trigger manifest/report parsing.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest


# ---------------------------------------------------------------------------
# Minimal async-session fake (select + commit + refresh + add/delete)
# ---------------------------------------------------------------------------


class _RowsResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> "_RowsResult":
        return self

    def all(self) -> list[Any]:
        return self._rows

    def scalar_one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None


class _FakeAsyncSession:
    """Covers the session calls sync / update_metrics / refresh make."""

    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows

    async def __aenter__(self) -> "_FakeAsyncSession":
        return self

    async def __aexit__(self, *_a: Any) -> bool:
        return False

    async def execute(self, _q: Any) -> _RowsResult:
        return _RowsResult(self.rows)

    def add(self, obj: Any) -> None:
        self.rows.append(obj)

    async def delete(self, row: Any) -> None:
        self.rows.remove(row)

    async def commit(self) -> None:
        return None

    async def refresh(self, _obj: Any) -> None:
        return None


def _session_factory(rows: list[Any]) -> Any:
    def _factory() -> _FakeAsyncSession:
        return _FakeAsyncSession(rows)

    return _factory


def _explode(*_a: Any, **_k: Any) -> Any:
    raise AssertionError("boot sync / list path must not read JSON or size dirs")


def _seed_catalog_project(projects: Path, name: str = "demo") -> Path:
    proj = projects / name
    (proj / "target").mkdir(parents=True)
    (proj / "dbt_project.yml").write_text(f"name: {name}\n", encoding="utf-8")
    return proj


def _seed_quality_project(projects: Path, name: str = "demo") -> Path:
    proj = projects / name
    proj.mkdir(parents=True)
    (proj / "dbt_project.yml").write_text(f"name: {name}\n", encoding="utf-8")
    (proj / "dbt_airflow_variables.yml").write_text(
        "DATA_QUALITY: 'True'\n", encoding="utf-8"
    )
    return proj


def _catalog_row(name: str, path: str) -> Any:
    from app.models.catalog import CatalogProject

    return CatalogProject(
        name=name, path=path, last_status="never", cron="0 5 * * *", enabled=True
    )


def _quality_row(name: str, path: str) -> Any:
    from app.models.quality import QualityProject

    return QualityProject(
        name=name, path=path, last_status="never", cron="0 6 * * *", enabled=True
    )


# ---------------------------------------------------------------------------
# (a) Boot/fast sync path performs NO manifest / report JSON reads
# ---------------------------------------------------------------------------


def test_catalog_boot_sync_reads_no_manifest_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.services.catalog.registry as cat_reg

    projects = tmp_path / "projects"
    proj = _seed_catalog_project(projects)
    (proj / "target" / "manifest.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(cat_reg, "_safe_read_json", _explode)
    monkeypatch.setattr(cat_reg, "_dir_size_bytes", _explode)
    monkeypatch.setattr(cat_reg, "SessionLocal", _session_factory([]))

    registry = cat_reg.CatalogRegistry(projects_root=projects)
    diff = asyncio.run(registry.sync_with_filesystem())

    assert diff["added"] == 1  # sync completed without any JSON read


def test_quality_boot_sync_reads_no_report_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.services.quality.registry as qual_reg

    projects = tmp_path / "projects"
    proj = _seed_quality_project(projects)
    reports = tmp_path / "reports" / "demo"
    reports.mkdir(parents=True)
    (reports / "alerts.json").write_text("[{}]", encoding="utf-8")

    monkeypatch.setattr(qual_reg, "_safe_read_json", _explode)
    monkeypatch.setattr(qual_reg, "_load_reports", _explode)
    monkeypatch.setattr(qual_reg, "SessionLocal", _session_factory([]))

    registry = qual_reg.ProjectRegistry(
        projects_root=projects, reports_root=tmp_path / "reports"
    )
    diff = asyncio.run(registry.sync_with_filesystem())

    assert diff["added"] == 1  # sync completed without any report JSON read


def test_boot_sync_keeps_purge_semantics_for_missing_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rows whose dir disappeared: f2dq purges, f2dc tombstones (disabled)."""
    import app.services.catalog.registry as cat_reg
    import app.services.quality.registry as qual_reg

    projects = tmp_path / "projects"
    projects.mkdir()
    _seed_quality_project(projects, "stays")

    cat_row = _catalog_row("ghost", str(projects / "ghost"))
    qual_row = _quality_row("ghost", str(projects / "ghost"))
    qual_rows: list[Any] = [qual_row]
    monkeypatch.setattr(cat_reg, "SessionLocal", _session_factory([cat_row]))
    monkeypatch.setattr(qual_reg, "SessionLocal", _session_factory(qual_rows))

    cat_diff = asyncio.run(
        cat_reg.CatalogRegistry(projects_root=projects).sync_with_filesystem()
    )
    qual_diff = asyncio.run(
        qual_reg.ProjectRegistry(
            projects_root=projects, reports_root=tmp_path / "reports"
        ).sync_with_filesystem()
    )

    assert cat_diff["missing"] == 1
    assert cat_row.enabled is False  # tombstoned, row survives (audit trail)
    assert qual_diff["purged"] == 1
    assert qual_row not in qual_rows  # orphan row session-deleted
    assert qual_diff["added"] == 1  # "stays" enrolled


# ---------------------------------------------------------------------------
# (b) Background refresh fills the metric columns afterwards
# ---------------------------------------------------------------------------


def test_catalog_background_refresh_fills_metric_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.services.catalog.registry as cat_reg

    projects = tmp_path / "projects"
    proj = _seed_catalog_project(projects)
    (proj / "target" / "manifest.json").write_text(
        json.dumps(
            {
                "nodes": {
                    "model.demo.a": {"columns": {"id": {}, "name": {}}},
                    "model.demo.b": {"columns": {"id": {}}},
                    "test.demo.something": {},
                }
            }
        ),
        encoding="utf-8",
    )
    site = tmp_path / "reports" / "demo" / "f2dc"
    site.mkdir(parents=True)
    (site / "index.html").write_text("<html>" + "x" * 100 + "</html>", encoding="utf-8")
    (site / "erd.json").write_text(
        json.dumps({"nodes": [], "edges": [{"src": "a", "dst": "b"}]}),
        encoding="utf-8",
    )

    row = _catalog_row("demo", str(proj))
    monkeypatch.setattr(cat_reg, "SessionLocal", _session_factory([row]))
    monkeypatch.setattr(cat_reg, "PROJECTS_ROOT", projects)
    monkeypatch.setattr(cat_reg, "REPORTS_ROOT", tmp_path / "reports")

    registry = cat_reg.CatalogRegistry(projects_root=projects)
    result = asyncio.run(registry.refresh_all_metrics())

    assert result == {"refreshed": 1, "failed": 0}
    assert row.model_count == 2
    assert row.column_count == 3
    assert row.has_erd is True
    assert row.last_built_size_bytes > 0


def test_quality_background_refresh_fills_count_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.services.quality.registry as qual_reg

    projects = tmp_path / "projects"
    proj = _seed_quality_project(projects)
    reports = tmp_path / "reports" / "demo"
    reports.mkdir(parents=True)
    (reports / "alerts.json").write_text(
        json.dumps(
            [{"type": "anomaly"}, {"type": "schema_change"}, {"type": "anomaly"}]
        ),
        encoding="utf-8",
    )
    (reports / "tests_history.json").write_text(
        json.dumps([{"t": 1}, {"t": 2}]), encoding="utf-8"
    )
    (reports / "tables_index.json").write_text(
        json.dumps({"tables": [{"schema_change_count": 4}]}), encoding="utf-8"
    )
    (reports / "monitored.json").write_text("[]", encoding="utf-8")
    (reports / "metadata.json").write_text("{}", encoding="utf-8")

    row = _quality_row("demo", str(proj))
    monkeypatch.setattr(qual_reg, "SessionLocal", _session_factory([row]))
    monkeypatch.setattr(qual_reg, "REPORTS_ROOT", tmp_path / "reports")

    registry = qual_reg.ProjectRegistry(
        projects_root=projects, reports_root=tmp_path / "reports"
    )
    result = asyncio.run(registry.refresh_all_metrics())

    assert result == {"refreshed": 1, "failed": 0}
    assert row.alert_count == 3
    assert row.schema_drift_count == 4
    assert row.test_count == 2


# ---------------------------------------------------------------------------
# (c) LIST request path serves DB-stored values — no JSON reads
# ---------------------------------------------------------------------------


def test_catalog_list_projects_serves_db_metrics_without_fs_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.services.catalog.registry as cat_reg

    projects = tmp_path / "projects"
    projects.mkdir()
    row = _catalog_row("demo", str(projects / "demo"))
    row.model_count = 7
    row.column_count = 42
    row.has_erd = True
    row.last_built_size_bytes = 1234

    monkeypatch.setattr(cat_reg, "_safe_read_json", _explode)
    monkeypatch.setattr(cat_reg, "_dir_size_bytes", _explode)
    monkeypatch.setattr(cat_reg, "SessionLocal", _session_factory([row]))

    registry = cat_reg.CatalogRegistry(projects_root=projects)
    summaries = asyncio.run(registry.list_projects())

    assert len(summaries) == 1
    s = summaries[0]
    assert (s.model_count, s.column_count) == (7, 42)
    assert s.has_erd is True
    assert s.last_built_size_bytes == 1234


def test_quality_list_projects_serves_db_counts_without_report_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.services.quality.registry as qual_reg

    projects = tmp_path / "projects"
    proj = _seed_quality_project(projects)
    row = _quality_row("demo", str(proj))
    row.alert_count = 3
    row.schema_drift_count = 1
    row.test_count = 12

    monkeypatch.setattr(qual_reg, "_safe_read_json", _explode)
    monkeypatch.setattr(qual_reg, "_load_reports", _explode)
    monkeypatch.setattr(qual_reg, "SessionLocal", _session_factory([row]))

    registry = qual_reg.ProjectRegistry(
        projects_root=projects, reports_root=tmp_path / "reports"
    )
    summaries = asyncio.run(registry.list_projects())

    assert len(summaries) == 1
    s = summaries[0]
    assert (s.alert_count, s.schema_drift_count, s.test_count) == (3, 1, 12)


# ---------------------------------------------------------------------------
# Background task resilience — never crashes the app
# ---------------------------------------------------------------------------


def test_background_metrics_refresh_swallows_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.services.catalog.registry as cat_reg
    import app.services.quality.registry as qual_reg
    from app.main import background_metrics_refresh

    def _boom(self: Any) -> Any:
        raise RuntimeError("metrics machinery on fire")

    monkeypatch.setattr(qual_reg.ProjectRegistry, "refresh_all_metrics", _boom)
    monkeypatch.setattr(cat_reg.CatalogRegistry, "refresh_all_metrics", _boom)

    asyncio.run(background_metrics_refresh())  # must not raise

"""``DELETE /projects/{name}`` must remove the dbt project directory.

Bug: ``unenroll()`` only dropped the registry row (+ reports), so the
filesystem sync — which runs on every app boot AND every CI sync —
re-registered any project whose directory still existed under
``/data/projects``. "Remove" never stuck (the stale ``sample-dbt-proj``
was exactly that). Both registries (f2dc + f2dq) now hard-delete the
project tree, guarded against path-traversal names.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest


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
    """Covers the session calls ``unenroll`` makes (execute/delete/commit)."""

    def __init__(self, rows: list[Any], deleted: list[Any]) -> None:
        self._rows = rows
        self._deleted = deleted

    async def __aenter__(self) -> "_FakeAsyncSession":
        return self

    async def __aexit__(self, *_a: Any) -> bool:
        return False

    async def execute(self, _q: Any) -> _RowsResult:
        return _RowsResult(self._rows)

    async def delete(self, row: Any) -> None:
        self._deleted.append(row)

    async def commit(self) -> None:
        return None


def _session_factory(rows: list[Any], deleted: list[Any]) -> Any:
    def _factory() -> _FakeAsyncSession:
        return _FakeAsyncSession(rows, deleted)

    return _factory


def _seed_project(root: Path, name: str) -> Path:
    proj = root / name
    proj.mkdir(parents=True)
    (proj / "dbt_project.yml").write_text(f"name: {name}\n", encoding="utf-8")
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
# f2dc — row gone AND directory gone
# ---------------------------------------------------------------------------


def test_catalog_unenroll_removes_row_dir_and_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.services.catalog.registry as cat_reg

    projects = tmp_path / "projects"
    proj = _seed_project(projects, "demo")
    reports = tmp_path / "reports"
    site = reports / "demo" / "f2dc"
    site.mkdir(parents=True)
    (site / "index.html").write_text("<html></html>", encoding="utf-8")

    row = _catalog_row("demo", str(proj))
    deleted: list[Any] = []
    monkeypatch.setattr(cat_reg, "SessionLocal", _session_factory([row], deleted))
    monkeypatch.setattr(cat_reg, "REPORTS_ROOT", reports)

    registry = cat_reg.CatalogRegistry(projects_root=projects)
    result = asyncio.run(registry.unenroll("demo"))

    assert result is not None
    assert result["registry_deleted"] is True
    assert result["project_tree_deleted"] is True
    assert result["reports_purged"] is True
    assert deleted == [row]  # the row was deleted from the session
    assert not proj.exists()  # the tree is gone — sync can't resurrect it
    assert not site.exists()


# ---------------------------------------------------------------------------
# f2dq — same contract
# ---------------------------------------------------------------------------


def test_quality_unenroll_removes_row_dir_and_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.services.quality.registry as qual_reg

    projects = tmp_path / "projects"
    proj = _seed_project(projects, "demo")
    reports = tmp_path / "reports"
    (reports / "demo").mkdir(parents=True)
    (reports / "demo" / "overview.json").write_text("{}", encoding="utf-8")

    row = _quality_row("demo", str(proj))
    deleted: list[Any] = []
    monkeypatch.setattr(qual_reg, "SessionLocal", _session_factory([row], deleted))

    registry = qual_reg.ProjectRegistry(
        projects_root=projects, reports_root=reports
    )
    result = asyncio.run(registry.unenroll("demo"))

    assert result is not None
    assert result["registry_deleted"] is True
    assert result["project_tree_deleted"] is True
    assert result["reports_purged"] is True
    assert deleted == [row]
    assert not proj.exists()
    assert not (reports / "demo").exists()


# ---------------------------------------------------------------------------
# Path traversal / safety guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("feature", ["f2dc", "f2dq"])
def test_unenroll_refuses_path_traversal_name(
    feature: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``../evil`` resolves outside the projects root → no-op, dir survives."""
    projects = tmp_path / "projects"
    projects.mkdir()
    outside = tmp_path / "evil"
    outside.mkdir()
    (outside / "dbt_project.yml").write_text("name: evil\n", encoding="utf-8")

    if feature == "f2dc":
        import app.services.catalog.registry as cat_reg

        row = _catalog_row("../evil", str(outside))
        deleted: list[Any] = []
        monkeypatch.setattr(cat_reg, "SessionLocal", _session_factory([row], deleted))
        registry = cat_reg.CatalogRegistry(projects_root=projects)
    else:
        import app.services.quality.registry as qual_reg

        row = _quality_row("../evil", str(outside))
        deleted = []
        monkeypatch.setattr(qual_reg, "SessionLocal", _session_factory([row], deleted))
        registry = qual_reg.ProjectRegistry(
            projects_root=projects, reports_root=tmp_path / "reports"
        )

    result = asyncio.run(registry.unenroll("../evil"))

    assert result is not None
    assert result["registry_deleted"] is True
    assert result["project_tree_deleted"] is False  # refused, nothing removed
    assert outside.exists()


@pytest.mark.parametrize("feature", ["f2dc", "f2dq"])
def test_unenroll_missing_directory_is_not_an_error(feature: str, tmp_path: Path) -> None:
    """Directory already gone → no crash, tree flag False."""
    projects = tmp_path / "projects"
    projects.mkdir()

    if feature == "f2dc":
        import app.services.catalog.registry as cat_reg

        registry = cat_reg.CatalogRegistry(projects_root=projects)
    else:
        import app.services.quality.registry as qual_reg

        registry = qual_reg.ProjectRegistry(
            projects_root=projects, reports_root=tmp_path / "reports"
        )

    assert registry._cleanup_project_dir("never-existed") is False

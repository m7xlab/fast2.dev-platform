"""Project rename — copy + 3-part rewrite (product decision).

Parts rewritten: folder name, ``dbt_project.yml`` ``name:`` and the
``profiles.yml`` profile (root key) — plus the paired ``profile:``
reference in ``dbt_project.yml``, without which the renamed copy cannot
resolve its profile. Nothing else is touched (no DAG_ID rewrites).
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app.services.dbt_mgmt import yaml_edit
from app.services.dbt_mgmt.rename import RenameError, rename_project_tree

FIXTURES = Path(__file__).parent / "fixtures" / "carbid_faker_sales"


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    shutil.copytree(FIXTURES, tmp_path / "carbid_faker_sales")
    return tmp_path


def _read(root: Path, project: str, filename: str) -> str:
    return (root / project / filename).read_text(encoding="utf-8")


def test_rename_move_semantics(root: Path) -> None:
    result = rename_project_tree(root, "carbid_faker_sales", "renamed_sales")
    assert result["source_removed"] is True
    assert not (root / "carbid_faker_sales").exists()
    assert (root / "renamed_sales").is_dir()

    doc = yaml_edit.parse(_read(root, "renamed_sales", "dbt_project.yml"))
    assert doc["name"] == "renamed_sales"
    assert doc["profile"] == "renamed_sales"

    profiles = yaml_edit.parse(_read(root, "renamed_sales", "profiles.yml"))
    assert "renamed_sales" in profiles and "carbid_faker_sales" not in profiles

    assert "dbt_project.yml:name" in result["changed_files"]
    assert "dbt_project.yml:profile" in result["changed_files"]
    assert "profiles.yml:profile-name" in result["changed_files"]


def test_rename_keep_original(root: Path) -> None:
    rename_project_tree(root, "carbid_faker_sales", "renamed_sales", keep_original=True)
    assert (root / "carbid_faker_sales").is_dir()
    assert (root / "renamed_sales").is_dir()
    # The original keeps its own name/identity.
    doc = yaml_edit.parse(_read(root, "carbid_faker_sales", "dbt_project.yml"))
    assert doc["name"] == "carbid_faker_sales"


def test_rename_preserves_comments(root: Path) -> None:
    rename_project_tree(root, "carbid_faker_sales", "renamed_sales")
    renamed = _read(root, "renamed_sales", "dbt_project.yml")
    original = FIXTURES.joinpath("dbt_project.yml").read_text(encoding="utf-8")
    assert renamed.count("#") == original.count("#")


def test_rename_rewrites_dag_ids(root: Path) -> None:
    """Phase 2 — DAG_IDs embedding the old project name follow the rename."""
    rename_project_tree(root, "carbid_faker_sales", "renamed_sales")
    dyn = _read(root, "renamed_sales", "dynamic_dag_config.yml")
    assert "bash_operator_renamed_sales_sales" in dyn
    assert "bash_operator_renamed_sales_customer_analytics" in dyn
    assert "bash_operator_carbid_faker_sales" not in dyn
    vars_raw = _read(root, "renamed_sales", "dbt_airflow_variables.yml")
    assert "DAG_ID: 'bash_operator_renamed_sales'" in vars_raw
    # Non-DAG_ID keys that embed the old name are out of scope — skipped.
    assert "DBT_PROJECT_NAME: 'carbid_faker_sales'" in vars_raw


def test_rename_skips_build_artefacts(root: Path) -> None:
    (root / "carbid_faker_sales" / "target").mkdir()
    (root / "carbid_faker_sales" / "target" / "manifest.json").write_text("{}")
    (root / "carbid_faker_sales" / "dbt_packages").mkdir()
    rename_project_tree(root, "carbid_faker_sales", "renamed_sales")
    assert not (root / "renamed_sales" / "target").exists()
    assert not (root / "renamed_sales" / "dbt_packages").exists()


# ---------------------------------------------------------------------------
# guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    ["../escape", "a/b", "..", "", ".hidden", "with space", "with.dot"],
)
def test_rename_rejects_unsafe_names(root: Path, bad: str) -> None:
    with pytest.raises(RenameError):
        rename_project_tree(root, "carbid_faker_sales", bad)
    with pytest.raises(RenameError):
        rename_project_tree(root, bad, "carbid_faker_sales")


def test_rename_rejects_same_name(root: Path) -> None:
    with pytest.raises(RenameError):
        rename_project_tree(root, "carbid_faker_sales", "carbid_faker_sales")


def test_rename_rejects_missing_source(root: Path) -> None:
    with pytest.raises(RenameError):
        rename_project_tree(root, "ghost_project", "renamed_sales")


def test_rename_rejects_existing_target(root: Path) -> None:
    (root / "taken").mkdir()
    with pytest.raises(RenameError):
        rename_project_tree(root, "carbid_faker_sales", "taken")
    # Original untouched after the failure.
    assert (root / "carbid_faker_sales").is_dir()

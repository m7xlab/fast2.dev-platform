"""Unit tests for the DATA_QUALITY enrollment gate."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services.quality.eligibility import (
    data_quality_flag,
    is_data_quality_enrolled,
    is_truthy,
    read_airflow_variables,
)


@pytest.mark.parametrize(
    "value,expected",
    [
        (True, True),
        (False, False),
        (None, False),
        (1, True),
        (0, False),
        (2, False),
        ("True", True),
        ("true", True),
        ("TRUE", True),
        ("1", True),
        ("yes", True),
        ("YES", True),
        ("on", True),
        ("False", False),
        ("false", False),
        ("0", False),
        ("no", False),
        ("off", False),
        ("", False),
        ("  true  ", True),
        ("maybe", False),
        ([], False),
        ({}, False),
    ],
)
def test_is_truthy(value, expected):
    assert is_truthy(value) is expected


def _write_project(
    root: Path,
    name: str,
    *,
    variables: str | None,
    filename: str = "dbt_airflow_variables.yml",
    with_dbt_project: bool = True,
) -> Path:
    proj = root / name
    proj.mkdir(parents=True)
    if with_dbt_project:
        (proj / "dbt_project.yml").write_text("name: test\n", encoding="utf-8")
    if variables is not None:
        (proj / filename).write_text(variables, encoding="utf-8")
    return proj


def test_nested_airflow_vars_data_quality_true(tmp_path: Path):
    proj = _write_project(
        tmp_path,
        "carbid_faker_sales",
        variables=(
            "BASH_SECRETS_DBT_PRJ_CARBID_FAKER_SALES:\n"
            "  DAG_ID: 'bash_operator_carbid_faker_sales'\n"
            "  DATA_QUALITY: 'True'\n"
            "  DBT_PROJECT_NAME: 'carbid_faker_sales'\n"
        ),
    )
    assert data_quality_flag(proj) == "True"
    assert is_data_quality_enrolled(proj) is True
    vars_ = read_airflow_variables(proj)
    assert vars_["DAG_ID"] == "bash_operator_carbid_faker_sales"


@pytest.mark.parametrize(
    "raw",
    [
        "DATA_QUALITY: 'False'\n",
        "DATA_QUALITY: false\n",
        "DATA_QUALITY: '0'\n",
        "DATA_QUALITY: 'no'\n",
        "DAG_ID: foo\n",  # key missing
    ],
)
def test_not_enrolled_when_flag_falsey_or_missing(tmp_path: Path, raw: str):
    proj = _write_project(tmp_path, "sample-dbt-proj", variables=raw)
    assert is_data_quality_enrolled(proj) is False


def test_flat_yaml_truthy(tmp_path: Path):
    proj = _write_project(
        tmp_path,
        "flat_proj",
        variables="DATA_QUALITY: true\nDAG_ID: x\n",
    )
    assert is_data_quality_enrolled(proj) is True


def test_k8s_filename_fallback(tmp_path: Path):
    proj = _write_project(
        tmp_path,
        "k8s_proj",
        variables="DATA_QUALITY: 'yes'\n",
        filename="k8s_dbt_airflow_variables.yml",
    )
    assert is_data_quality_enrolled(proj) is True


def test_missing_dbt_project_yml(tmp_path: Path):
    proj = _write_project(
        tmp_path,
        "no_dbt",
        variables="DATA_QUALITY: 'True'\n",
        with_dbt_project=False,
    )
    assert is_data_quality_enrolled(proj) is False


def test_missing_directory(tmp_path: Path):
    assert is_data_quality_enrolled(tmp_path / "does-not-exist") is False


def test_scan_filesystem_respects_enrollment_gate(tmp_path: Path):
    from app.services.quality.registry import ProjectRegistry

    projects = tmp_path / "projects"
    reports = tmp_path / "reports"
    projects.mkdir()
    reports.mkdir()

    _write_project(
        projects,
        "carbid_faker_sales",
        variables=(
            "BASH_SECRETS_DBT_PRJ_X:\n"
            "  DATA_QUALITY: 'True'\n"
            "  DBT_PROJECT_NAME: carbid_faker_sales\n"
        ),
    )
    _write_project(
        projects,
        "sample-dbt-proj",
        variables="DATA_QUALITY: 'False'\n",
    )
    _write_project(projects, "no_vars", variables=None)

    reg = ProjectRegistry(projects_root=projects, reports_root=reports)
    enrolled = [n for n, _ in reg.scan_filesystem(enrolled_only=True)]
    all_names = [n for n, _ in reg.scan_filesystem(enrolled_only=False)]

    assert enrolled == ["carbid_faker_sales"]
    assert set(all_names) == {
        "carbid_faker_sales",
        "sample-dbt-proj",
        "no_vars",
    }

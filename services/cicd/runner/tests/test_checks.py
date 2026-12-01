import subprocess
from pathlib import Path

import pytest
import yaml

from fast2dev_ci.checks import (
    DEFAULT_BOUNCER,
    _bouncer_config,
    parse_yamllint,
    print_yaml_findings,
    sql_lint,
    summarize_bouncer,
    yaml_lint,
)
from fast2dev_ci.project import Project
from fast2dev_ci.util import CIError


def test_default_bouncer_covers_branch_ci_checks():
    cfg = yaml.safe_load(DEFAULT_BOUNCER.read_text())
    names = [c["name"] for c in cfg["manifest_checks"]]
    for required in (
        "check_model_documentation_coverage",
        "check_model_has_unique_test",
        "check_model_has_tests_by_name",
        "check_source_description_populated",
        "check_source_not_orphaned",
        "check_model_min_downstream_models",
        "check_model_names",
    ):
        assert required in names
    not_null = next(c for c in cfg["manifest_checks"] if c["name"] == "check_model_has_tests_by_name")
    assert "not_null" in not_null["test_names"]


def test_summarize_bouncer_lists_failed_checks(capsys):
    passed, warnings, errors = summarize_bouncer(
        [
            {"check_run_id": "check_model_has_unique_test:0:orders", "outcome": "success", "severity": "error"},
            {
                "check_run_id": "check_model_has_unique_test:0:customers",
                "outcome": "failed",
                "severity": "error",
                "failure_message": "`customers` does not have a uniqueness test.",
                "file_path": "models/customers.sql",
            },
            {
                "check_run_id": "check_source_not_orphaned:1:raw.events",
                "outcome": "failed",
                "severity": "warn",
                "failure_message": "Source `raw.events` is orphaned.",
                "file_path": "models/sources.yml",
            },
        ]
    )
    assert (passed, warnings, errors) == (1, 1, 1)
    out = capsys.readouterr()
    text = out.out + out.err
    assert "check_model_has_unique_test  (1)" in text
    assert "models/customers.sql" in text
    assert "`customers` does not have a uniqueness test." in text
    assert "check_source_not_orphaned  (1)" in text
    assert "❌" in text
    assert "⚠️" in text


def test_summarize_bouncer_all_passed(capsys):
    assert summarize_bouncer([{"check_run_id": "check_model_names:0", "outcome": "success"}]) == (1, 0, 0)
    out = capsys.readouterr().out
    assert "1 passed" in out
    assert "check_model_names  passed (1)" in out
    assert DEFAULT_BOUNCER.exists()
    assert Path(DEFAULT_BOUNCER).name == "dbt-bouncer.yml"


def test_platform_bouncer_config_points_at_project_target(tmp_path):
    from fast2dev_ci.project import Project

    project = Project(tmp_path / "shop")
    project.path.mkdir()
    cfg = yaml.safe_load(_bouncer_config(project).read_text())
    assert cfg["dbt_artifacts_dir"] == str((project.path / "target").resolve())
    assert (project.path / "target" / "f2d-dbt-bouncer.yml").exists()


def test_parse_yamllint_rows():
    text = (
        "./dynamic_dag_config.yml:6:18: [warning] too few spaces before comment: expected 2 (comments)\n"
        "models/marts/customer_analytics.yml:247:25: [warning] trailing spaces (trailing-spaces)\n"
        "bad line without a match\n"
    )
    rows = parse_yamllint(text)
    assert [(r["file"], r["loc"], r["level"], r["rule"]) for r in rows] == [
        ("dynamic_dag_config.yml", "6:18", "warning", "comments"),
        ("models/marts/customer_analytics.yml", "247:25", "warning", "trailing-spaces"),
    ]
    assert "too few spaces" in rows[0]["message"]


def test_print_yaml_findings_table(capsys):
    print_yaml_findings(
        [
            {
                "file": "dynamic_dag_config.yml",
                "loc": "6:18",
                "level": "warning",
                "rule": "comments",
                "message": "too few spaces before comment: expected 2",
            }
        ]
    )
    out = capsys.readouterr().out
    assert "file" in out and "loc" in out and "rule" in out
    assert "dynamic_dag_config.yml" in out
    assert "6:18" in out
    assert "comments" in out


def test_yaml_lint_warnings_do_not_fail(tmp_path, capsys, monkeypatch):
    (tmp_path / "a.yml").write_text("x: 1\n")
    (tmp_path / "yamllint-config.yaml").write_text("extends: default\n")

    def fake_run(cmd, **kwargs):
        assert "-f" in cmd and "parsable" in cmd
        assert kwargs.get("label", "").startswith("yamllint -c yamllint-config.yaml --")
        return subprocess.CompletedProcess(
            cmd, 0, stdout="a.yml:1:10: [warning] trailing spaces (trailing-spaces)\n", stderr=""
        )

    monkeypatch.setattr("fast2dev_ci.checks.run", fake_run)
    yaml_lint(Project(tmp_path))
    out = capsys.readouterr().out
    assert "YAML passed with 1 warning(s)" in out
    assert "YAML is clean" not in out
    assert "trailing-spaces" in out


def test_yaml_lint_errors_fail(tmp_path, monkeypatch):
    (tmp_path / "a.yml").write_text("x: 1\n")

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd, 1, stdout="a.yml:1:1: [error] duplication of key (key-duplicates)\n", stderr=""
        )

    monkeypatch.setattr("fast2dev_ci.checks.run", fake_run)
    with pytest.raises(CIError, match="YAML lint failed"):
        yaml_lint(Project(tmp_path))


def _lint_project(tmp_path, monkeypatch, sql):
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "m.sql").write_text(sql)
    monkeypatch.setattr(Project, "drop_quality_packages", lambda self: None)
    monkeypatch.setattr(Project, "deps", lambda self: None)
    monkeypatch.setattr("fast2dev_ci.checks._dbtf_version", lambda: "2.0.12")
    return Project(tmp_path)


def test_sql_lint_passes_clean_files(tmp_path, capsys, monkeypatch):
    project = _lint_project(tmp_path, monkeypatch, "select 1\n")

    def fake_run(cmd, **kwargs):
        assert cmd[:3] == ["dbtf", "lint", "models/m.sql"] and "github-annotation" in cmd
        return subprocess.CompletedProcess(cmd, 0, stdout="Started linting 1 file\n", stderr="")

    monkeypatch.setattr("fast2dev_ci.checks.run", fake_run)
    sql_lint(project, ["models/m.sql", "macros/x.sql", "models/gone.sql"])
    out = capsys.readouterr().out
    assert "2.0.12" in out and "PASS" in out
    assert "passed linting" in out


def test_sql_lint_fails_on_findings(tmp_path, monkeypatch):
    project = _lint_project(tmp_path, monkeypatch, "SELECT 1\n")

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd, 1,
            stdout="Started linting 1 file\n::error file=models/m.sql,line=1,col=1,title=CP01::Keywords must be lower case\n",
            stderr="",
        )

    monkeypatch.setattr("fast2dev_ci.checks.run", fake_run)
    with pytest.raises(CIError, match="SQL lint failed"):
        sql_lint(project, ["models/m.sql"])


def test_sql_lint_fails_when_dbtf_cannot_run(tmp_path, monkeypatch):
    project = _lint_project(tmp_path, monkeypatch, "select 1\n")
    monkeypatch.setattr(
        "fast2dev_ci.checks.run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 2, stdout="error: profile not found", stderr=""),
    )
    with pytest.raises(CIError, match="SQL lint failed"):
        sql_lint(project, ["models/m.sql"])


def test_parse_dbtf_lint_keeps_rule_findings_only():
    from fast2dev_ci.checks import parse_dbtf_lint

    text = "\n".join([
        "Started linting 1 file",
        "::error file=models/a.sql,line=3,col=5,title=CV03::Trailing comma",
        "::error file=models/a.sql,line=3,col=5,title=CV03::Trailing comma",
        "::warning file=dbt_project.yml,line=1,col=1,title=Migration::not a lint rule",
        "::error file=models/b.sql,line=10,end_line=10,col=1,end_column=4,title=AL05::Unused alias",
    ])
    rows = parse_dbtf_lint(text)
    assert [(r["file"], r["loc"], r["rule"]) for r in rows] == [
        ("models/a.sql", "3:5", "CV03"),
        ("models/b.sql", "10:1", "AL05"),
    ]

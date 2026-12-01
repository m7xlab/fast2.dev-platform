import json

from click.testing import CliRunner

from fast2dev_ci.cli import main


def test_notify_exit_codes(tmp_path):
    runner = CliRunner()
    failures = json.dumps([{"displayName": "lint-sql(ivdrive)", "message": "exit code 1"}])
    bad = runner.invoke(main, ["notify", "--status", "Failed", "--failures", failures, "--url", "http://argo/wf"])
    assert bad.exit_code == 1
    assert "lint-sql(ivdrive)" in bad.output
    assert runner.invoke(main, ["notify", "--status", "Succeeded", "--failures", "null"]).exit_code == 0


def test_notify_joins_argo_ui_url(monkeypatch):
    monkeypatch.setenv("ARGO_UI_URL", "https://workflows.example")
    runner = CliRunner()
    result = runner.invoke(main, ["notify", "--status", "Succeeded", "--failures", "[]", "--url", "/workflows/ns/wf"])
    assert result.exit_code == 0
    assert "https://workflows.example/workflows/ns/wf" in result.output


def test_tags_single_dag_project(tmp_path, monkeypatch):
    from conftest import make_project
    from fast2dev_ci.gitops import Changes

    repo = tmp_path / "src"
    make_project(repo, "ivdrive", {"DYNAMIC_DAG": "False"})
    Changes(mode="pr", revision="r", base="b", files=["ivdrive/models/a.sql"], projects=["ivdrive"]).save(repo)
    result = CliRunner().invoke(main, ["tags", "--repo", str(repo), "--project", "ivdrive"])
    assert result.exit_code == 0, result.output
    out = tmp_path / "outputs"
    assert json.loads((out / "dags").read_text()) == ["__single__"]
    assert (out / "skip").read_text() == "false"


def test_unknown_project_is_a_clean_error(tmp_path):
    result = CliRunner().invoke(main, ["quality", "--repo", str(tmp_path), "--project", "nope"])
    assert result.exit_code == 1
    assert "not a dbt project" in result.output


def test_e2e_teardown_skips_when_workflow_failed(monkeypatch, tmp_path):
    """Failed Argo onExit must not delete BASH_SECRETS_*, DAGs or e2e datasets."""
    monkeypatch.setenv("F2D_WORKFLOW_STATUS", "Failed")
    called = {"teardown": False, "clean": False}

    def boom(*_a, **_k):
        called["teardown"] = True
        raise AssertionError("destructive teardown must not run on Failed")

    monkeypatch.setattr("fast2dev_ci.cli.airflow_deploy.teardown", boom)
    monkeypatch.setattr("fast2dev_ci.cli.e2e.clean_data", lambda *_a, **_k: called.__setitem__("clean", True))
    result = CliRunner().invoke(
        main,
        [
            "e2e",
            "teardown",
            "--repo",
            str(tmp_path),
            "--project",
            "carbid_faker_sales",
            "--branch",
            "DD_261011_GKFIX",
            "--revision",
            "0832430",
            "--repo-url",
            "https://example.com/dbt.git",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "skipping destructive e2e teardown" in result.output
    assert called == {"teardown": False, "clean": False}

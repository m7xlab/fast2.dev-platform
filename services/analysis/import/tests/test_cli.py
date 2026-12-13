from click.testing import CliRunner

from conftest import make_project
from fast2dev_bi.cli import main


def test_bad_mode(tmp_path):
    result = CliRunner().invoke(main, ["--mode", "nope", "--project-dir", str(tmp_path)])
    assert result.exit_code == 2


def test_missing_project_dir(tmp_path):
    result = CliRunner().invoke(main, ["--mode", "validate", "--project-dir", str(tmp_path / "missing")])
    assert result.exit_code == 2


def test_no_platform_is_noop(tmp_path):
    result = CliRunner().invoke(main, ["--mode", "validate", "--project-dir", str(tmp_path)])
    assert result.exit_code == 0
    assert "nothing to do" in result.output


def test_external_bi_is_noop(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_ANALYSIS_PLATFORM", "None")
    result = CliRunner().invoke(main, ["--mode", "deploy", "--project-dir", str(tmp_path)])
    assert result.exit_code == 0
    assert "nothing to do" in result.output


def test_disabled_project_skips(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_ANALYSIS_PLATFORM", "lightdash")
    path = make_project(tmp_path, values={"DATA_ANALYSIS_PROJECT": "false", "DBT_PROJECT_NAME": "ivdrive"})
    result = CliRunner().invoke(main, ["--mode", "validate", "--project-dir", str(path)])
    assert result.exit_code == 0, result.output
    assert "disabled" in result.output


def test_empty_analysis_project_skips(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_ANALYSIS_PLATFORM", "superset")
    path = make_project(tmp_path, values={"DATA_ANALYSIS_PROJECT": ""})
    result = CliRunner().invoke(main, ["--mode", "deploy", "--project-dir", str(path)])
    assert result.exit_code == 0
    assert "disabled" in result.output


def test_unknown_platform(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_ANALYSIS_PLATFORM", "tableau")
    path = make_project(tmp_path, values={"DATA_ANALYSIS_PROJECT": "true"})
    result = CliRunner().invoke(main, ["--mode", "validate", "--project-dir", str(path)])
    assert result.exit_code == 1
    assert "unsupported DATA_ANALYSIS_PLATFORM" in result.output


def test_validate_non_lightdash_compiles_only(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_ANALYSIS_PLATFORM", "superset")
    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "bigquery")
    monkeypatch.setenv("GCP_SA_SECRET", "e30=")  # {}
    path = make_project(tmp_path, values={"DATA_ANALYSIS_PROJECT": "true"})
    called = []

    def fake_run(cmd, **kwargs):
        called.append(list(cmd))

        class R:
            returncode = 0
            stdout = ""

        return R()

    monkeypatch.setattr("fast2dev_bi.util.run", fake_run)
    monkeypatch.setattr("fast2dev_bi.warehouse.run", fake_run)
    monkeypatch.setattr("fast2dev_bi.project.run", fake_run)

    result = CliRunner().invoke(main, ["--mode", "validate", "--project-dir", str(path)])
    assert result.exit_code == 0, result.output
    assert "compiled" in result.output
    dbt_cmds = [c for c in called if c and c[0] == "dbt"]
    assert any(c[1] == "compile" for c in dbt_cmds)
    assert not any(c[1] == "run" for c in dbt_cmds)
    assert not any(c[1] == "docs" for c in dbt_cmds)

"""The FinOps dbt job refreshes tables built by an older dbt_bigquery_monitoring once."""
import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path("utils/templates/control_plane_warehouse_stats_template/bigquery_usage/scripts/run_monitoring.py")


@pytest.fixture()
def runner(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("run_monitoring", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    (tmp_path / "dbt_packages" / "dbt_bigquery_monitoring").mkdir(parents=True)
    monkeypatch.setattr(module, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(module, "build_vars", lambda env: {"enable_gcp_billing_export": False})
    return module


def _fake(state, calls, operation_rc=0):
    def run(cmd, env=None, cwd=None, capture_output=True, text=True):
        calls.append(cmd)
        out = f"12:00:00  FAST2DEV_GRAIN={state}\n" if state else "boom"
        return subprocess.CompletedProcess(cmd, operation_rc, stdout=out, stderr="")

    def call(cmd, env=None, cwd=None):
        calls.append(cmd)
        return 0
    return run, call


@pytest.mark.parametrize("state,refreshed", [("old", True), ("current", False), ("absent", False), (None, False)])
def test_old_tables_get_one_full_refresh_before_the_build(runner, monkeypatch, state, refreshed):
    calls = []
    run, call = _fake(state, calls, operation_rc=0 if state else 1)
    monkeypatch.setattr(runner.subprocess, "run", run)
    monkeypatch.setattr(runner.subprocess, "call", call)
    assert runner.run_dbt({}, ["build"]) == 0
    steps = [c[1:c.index("--project-dir")] for c in calls]
    assert steps[0] == ["run-operation", "fast2dev_monitoring_grain"]
    full = [s for s in steps if "--full-refresh" in s]
    if refreshed:
        assert full == [["run", "--select", *runner.GRAIN_REFRESH_MODELS, "--full-refresh"]]
        assert steps.index(full[0]) < steps.index(["build"])
    else:
        assert full == []
    assert steps[-1] == ["build"]


def test_other_commands_skip_the_check(runner, monkeypatch):
    calls = []
    run, call = _fake("old", calls)
    monkeypatch.setattr(runner.subprocess, "run", run)
    monkeypatch.setattr(runner.subprocess, "call", call)
    runner.run_dbt({}, ["test"])
    assert [c[1] for c in calls] == ["test"]


def test_package_is_pinned_to_the_fingerprint_release():
    root = SCRIPT.parent.parent
    assert "version: 0.27.0" in (root / "packages.yml").read_text()
    assert "fast2dev_monitoring_grain" in (root / "dbt_project.yml").read_text()
    assert not (root / "macros" / "materialization_information_schema_batched_table.sql").exists()

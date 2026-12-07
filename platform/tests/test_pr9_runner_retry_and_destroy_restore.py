"""Runner extras retry while the webhook is not serving; destroy restores phase-6 files."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from cli.main import needs_phase6_restore

RUNNER = Path(__file__).resolve().parents[1] / "deployers/services/data_services/1.0_cicd_workload_runner.py"
spec = importlib.util.spec_from_file_location("cicd_workload_runner", RUNNER)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


@pytest.mark.parametrize("msg", [
    'Internal error occurred: failed calling webhook "x": connection refused',
    'failed to call webhook: Post "https://svc:9443/validate": EOF',
    "dial tcp 10.0.0.1:9443: connect: connection refused",
])
def test_webhook_error_retries_then_succeeds(msg):
    calls, sleeps = [], []

    def deploy():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError(msg)
        return "ok"

    assert runner.deploy_with_webhook_retry(deploy, sleep=sleeps.append) == "ok"
    assert len(calls) == 3 and sleeps == [10, 10]


def test_other_error_raises_without_retry():
    calls = []

    def deploy():
        calls.append(1)
        raise RuntimeError("chart not found")

    with pytest.raises(RuntimeError, match="chart not found"):
        runner.deploy_with_webhook_retry(deploy, sleep=lambda _s: None)
    assert len(calls) == 1


def test_webhook_error_gives_up_after_attempts():
    calls = []

    def deploy():
        calls.append(1)
        raise RuntimeError("failed calling webhook")

    with pytest.raises(RuntimeError):
        runner.deploy_with_webhook_retry(deploy, attempts=4, sleep=lambda _s: None)
    assert len(calls) == 4


def _state(provider="gcp", finalized=True):
    return SimpleNamespace(config={"cloud_provider": provider}, deployment_finalized=finalized)


def test_restore_needed_when_finalized_and_root_hcl_missing(tmp_path):
    assert needs_phase6_restore(_state(), base=tmp_path)


def test_no_restore_when_root_hcl_present(tmp_path):
    root = tmp_path / "terraform/google_cloud/terragrunt/bi-platform/root.hcl"
    root.parent.mkdir(parents=True)
    root.write_text("")
    assert not needs_phase6_restore(_state(), base=tmp_path)


def test_no_restore_when_not_finalized_or_unknown_cloud(tmp_path):
    assert not needs_phase6_restore(_state(finalized=False), base=tmp_path)
    assert not needs_phase6_restore(_state(provider="onprem"), base=tmp_path)

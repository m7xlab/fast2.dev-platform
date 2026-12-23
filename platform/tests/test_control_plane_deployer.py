"""Control plane deployer: cluster targeting and the first FinOps statistics run."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

PLATFORM_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture()
def module(monkeypatch):
    monkeypatch.chdir(PLATFORM_DIR)
    spec = importlib.util.spec_from_file_location(
        "control_plane_deployer", PLATFORM_DIR / "deployers/services/data_services/12.0_control_plane.py"
    )
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def _bare(module, finops_enabled=True):
    deployer = module.ControlPlaneDeployer.__new__(module.ControlPlaneDeployer)
    deployer.dry_run = False
    deployer.finops_enabled = finops_enabled
    deployer.namespace = "data-control-plane"
    deployer.kube_config = "/tmp/acme-kubeconfig.yaml"
    deployer.deployment_name = "fast2dev-acme-control-plane"
    return deployer


def _cluster(monkeypatch, module, last_schedule="", first_job_exists=False):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if "cronjob" in command and "get" in command:
            return SimpleNamespace(returncode=0, stdout=last_schedule, stderr="")
        if "job" in command and "get" in command:
            return SimpleNamespace(returncode=0 if first_job_exists else 1, stdout="job/x" if first_job_exists else "", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(module.subprocess, "run", run)
    return calls


def test_first_statistics_run_is_started_when_the_cronjob_never_ran(module, monkeypatch):
    calls = _cluster(monkeypatch, module)
    assert _bare(module)._start_first_warehouse_stats_run() is True
    created = calls[-1]
    assert created[-4:] == ["create", "job", "fast2dev-acme-control-plane-warehouse-stats-initial",
                            "--from=cronjob/fast2dev-acme-control-plane-warehouse-stats"]
    assert all("/tmp/acme-kubeconfig.yaml" in call for call in calls)


@pytest.mark.parametrize("state", [{"last_schedule": "2026-11-27T03:15:00Z"}, {"first_job_exists": True}])
def test_first_statistics_run_is_not_repeated(module, monkeypatch, state):
    calls = _cluster(monkeypatch, module, **state)
    assert _bare(module)._start_first_warehouse_stats_run() is False
    assert not [call for call in calls if "create" in call]


def test_no_statistics_run_when_finops_is_disabled(module, monkeypatch):
    calls = _cluster(monkeypatch, module)
    assert _bare(module, finops_enabled=False)._start_first_warehouse_stats_run() is False
    assert calls == []


def test_helm_install_targets_the_deployer_kubeconfig():
    source = (PLATFORM_DIR / "deployers/services/data_services/12.0_control_plane.py").read_text()
    install = source[source.index('"upgrade",'):source.index("result = self._run(cmd")]
    assert '"--kubeconfig"' in install and "self.kube_config" in install


def _secret_lookup(monkeypatch, module, stored=""):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[:3] == ["kubectl", "get", "secret"]:
            out = module.base64.b64encode(stored.encode()).decode() if stored else ""
            return SimpleNamespace(returncode=0 if stored else 1, stdout=out, stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    monkeypatch.setattr(module.subprocess, "run", run)
    return calls


def test_redeploy_keeps_the_running_session_secret(module, monkeypatch):
    calls = _secret_lookup(monkeypatch, module, stored="keep-me")
    deployer = _bare(module)
    deployer.session_secret = None
    assert deployer._session_secret() == "keep-me"
    assert calls[0][3] == "fast2dev-acme-control-plane-secrets"


def test_first_install_generates_a_session_secret(module, monkeypatch):
    calls = _secret_lookup(monkeypatch, module)
    deployer = _bare(module)
    deployer.session_secret = None
    secret = deployer._session_secret()
    assert len(secret) == 96 and deployer._session_secret() == secret
    assert calls[0][3] == "fast2dev-acme-control-plane-secrets"


def test_explicit_session_secret_wins(module, monkeypatch):
    calls = _secret_lookup(monkeypatch, module, stored="live")
    deployer = _bare(module)
    deployer.session_secret = "given"
    assert deployer._session_secret() == "given" and not calls


def test_platform_version_comes_from_the_release_pyproject(module, monkeypatch, tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "fast2dev"\nversion = "9.8.7"\n')
    monkeypatch.setenv("FAST2DEV_REPO_ROOT", str(tmp_path))
    assert _bare(module)._platform_version() == "9.8.7"


def test_platform_version_reaches_the_console_config():
    import re

    root = PLATFORM_DIR.parent
    expected = re.search(r'^version = "([^"]+)"', (root / "pyproject.toml").read_text(), re.MULTILINE).group(1)
    chart = PLATFORM_DIR / "charts/data_services_charts/data_control_plane"
    assert 'platformVersion: "{{ platform_version }}"' in (chart / "template_values.yaml.j2").read_text()
    assert "PLATFORM_VERSION: {{ .Values.app.platformVersion" in (chart / "templates/configmap.yaml").read_text()
    assert expected

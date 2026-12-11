"""A service that fails its deploy or readiness gate is retried on the next run."""
import json
import subprocess
from types import SimpleNamespace

import cli.main as cli_main
from cli.state import DeploymentState


def _state(tmp_path):
    return DeploymentState(path=str(tmp_path / "state.json"), record_progress=False)


def test_failed_service_is_not_deployed_and_success_clears_it(tmp_path):
    state = _state(tmp_path)
    state.mark_service_deployed("infrastructure_services", "9.0_idp_sso_manager")
    state.mark_service_failed("infrastructure_services", "9.0_idp_sso_manager", "vault-oidc-config timed out")
    assert not state.is_service_deployed("infrastructure_services", "9.0_idp_sso_manager")
    assert state.is_service_failed("infrastructure_services", "9.0_idp_sso_manager")
    state.mark_service_deployed("infrastructure_services", "9.0_idp_sso_manager")
    assert state.is_service_deployed("infrastructure_services", "9.0_idp_sso_manager")
    assert not state.is_service_failed("infrastructure_services", "9.0_idp_sso_manager")


def test_reconcile_does_not_mark_a_failed_service_deployed(tmp_path, monkeypatch):
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("")
    state = _state(tmp_path)
    state.mark_service_failed("infrastructure_services", "9.0_idp_sso_manager", "gate failed")
    manager = cli_main.DeploymentManager.__new__(cli_main.DeploymentManager)
    manager.state = state
    state.kubeconfig_path = str(kubeconfig)
    releases = [{"name": "idp-sso-manager", "namespace": "sso-keycloak", "status": "deployed"},
                {"name": "cert-manager", "namespace": "cert-manager", "status": "deployed"}]
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps(releases)))
    manager._reconcile_secret_operator_state()
    assert not state.is_service_deployed("infrastructure_services", "9.0_idp_sso_manager")
    assert state.is_service_deployed("infrastructure_services", "2.0_cert_manager")


def test_interrupted_service_is_not_reconciled_as_deployed(tmp_path, monkeypatch):
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("")
    state = _state(tmp_path)
    state.mark_service_started("data_services", "7.0_data_governance")
    manager = cli_main.DeploymentManager.__new__(cli_main.DeploymentManager)
    manager.state = state
    state.kubeconfig_path = str(kubeconfig)
    releases = [{"name": "data-governance", "namespace": "data-governance", "status": "deployed"}]
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps(releases)))
    manager._reconcile_secret_operator_state()
    assert not state.is_service_deployed("data_services", "7.0_data_governance")
    state.mark_service_deployed("data_services", "7.0_data_governance")
    assert state.is_service_deployed("data_services", "7.0_data_governance")


def test_every_deploy_loop_records_the_start_before_deploying():
    src = (cli_main.Path(cli_main.__file__)).read_text()
    for group in ("infrastructure_services", "data_services"):
        start = src.index(f'self.state.mark_service_started("{group}", service_file)')
        assert start < src.index(f'self.state.mark_service_deployed("{group}", service_file', start)

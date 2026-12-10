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

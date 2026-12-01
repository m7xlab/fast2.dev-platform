"""Phase 6 reads the Argo token while the kubeconfig still exists."""
from types import SimpleNamespace

from cli import main
from utils import infrastructure_deployment_operator as ido


def test_argo_token_fetched_before_cleanup(monkeypatch):
    events = []

    class FakeOperator:
        def __init__(self, **kwargs):
            events.append(("init", kwargs.get("bi_tool")))

        def collect_and_store_infrastructure(self):
            events.append("collect")
            return {"status": "success", "messages": []}

        def local_key_path(self):
            return "/k"

    monkeypatch.setattr(ido, "InfrastructureDeploymentOperator", FakeOperator)
    manager = object.__new__(main.DeploymentManager)
    manager.dry_run = False
    manager.state = SimpleNamespace(
        deployment_finalized=False, infrastructure_deployed=True, secrets_generated=True,
        repositories_configured=True, infra_services_deployed=True, data_services_deployed=True,
        config={"customer": "acme", "domain_name": "x.io", "cloud_provider": "gcp", "data_bi_system": "superset"},
        deployed_services={}, path=None, save=lambda: None, kubeconfig_path="/kc",
    )
    monkeypatch.setattr(manager, "_collect_finalization_parameters", lambda: {
        "customer": "acme", "cloud_provider": "gcp", "git_provider": "gitlab",
        "git_repo_url": "u", "kube_config_path": "/kc", "git_access_token": "t"}, raising=False)
    monkeypatch.setattr(manager, "_fetch_argo_workflow_sa_token",
                        lambda: events.append("fetch") or "tok", raising=False)
    shown = []
    monkeypatch.setattr(manager, "_display_argo_workflow_sa_token_instructions",
                        lambda token=None: shown.append(token), raising=False)
    monkeypatch.setattr(manager, "_display_backup_notice", lambda: None, raising=False)

    manager.phase_6_finalize()

    assert events[0] == ("init", "superset")
    assert events.index("fetch") < events.index("collect")
    assert shown == ["tok"]

"""Phase 6 explains how to read the Argo token (built while the kubeconfig still exists) and never prints the token."""
from types import SimpleNamespace

from cli import main
from utils import infrastructure_deployment_operator as ido


def test_phase6_shows_argo_instructions_without_token(monkeypatch):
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
    monkeypatch.setattr(manager, "_argo_token_command",
                        lambda: events.append("command") or "kubectl --kubeconfig /kc get secret x", raising=False)
    shown = []
    monkeypatch.setattr(manager, "_display_argo_workflow_sa_token_instructions",
                        lambda command=None: shown.append(command), raising=False)
    monkeypatch.setattr(manager, "_display_backup_notice", lambda: None, raising=False)

    manager.phase_6_finalize()

    assert events[0] == ("init", "superset")
    assert events.index("command") < events.index("collect")
    assert shown == ["kubectl --kubeconfig /kc get secret x"]
    assert not hasattr(main.DeploymentManager, "_fetch_argo_workflow_sa_token")


def test_argo_instructions_print_command_not_token(tmp_path, capsys):
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("")
    manager = object.__new__(main.DeploymentManager)
    manager.state = SimpleNamespace(
        kubeconfig_path=str(kubeconfig),
        config={"secrets_data_repo_url": "https://github.com/acme/dbt-project", "secrets_git_provider": "github"},
    )

    manager._display_argo_workflow_sa_token_instructions()

    out = capsys.readouterr().out
    assert f"kubectl --kubeconfig {kubeconfig} get secret {main.ARGO_SUBMITTER_TOKEN_SECRET}" in out
    assert "| base64 -d" in out
    assert "ARGO_WORKFLOW_SA_TOKEN" in out
    assert "Secrets and variables" in out
    assert "dbt project repository: https://github.com/acme/dbt-project" in out

"""The deployment repository README lists the commands that really ran, with no secrets."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from cli import command_record as cr
from utils import infrastructure_deployment_operator as ido


@pytest.fixture()
def record_file(tmp_path, monkeypatch):
    path = tmp_path / "deploy_commands.json"
    monkeypatch.setattr(cr, "RECORD_FILE", path)
    return path


def test_secrets_and_the_local_kubeconfig_never_reach_the_record(record_file):
    cr.record(["helm", "upgrade", "-i", "data-cicd-workflow-templates", "charts/x", "--namespace", "data-cicd-workflows",
               "--set", "settings.ARGO_UI_URL=https://workflows.example.com", "--set", "auth.clientSecret=s3cr3t",
               "--kubeconfig", "/Users/me/.kube/prod.yaml"], record_file)
    text = record_file.read_text()
    assert "s3cr3t" not in text and "/Users/me" not in text
    args = cr.ordered(record_file)[0]["args"]
    assert "auth.clientSecret=<from-vault>" in args
    assert "settings.ARGO_UI_URL=https://workflows.example.com" in args
    assert args[args.index("--kubeconfig") + 1] == "kubeconfig.yaml"


def test_only_deploy_commands_are_kept_and_the_first_order_stays(record_file):
    cr.record(["helm", "repo", "update"], record_file)
    cr.record(["kubectl", "get", "pods"], record_file)
    cr.record(["helm", "upgrade", "-i", "vault", "hashicorp/vault", "--namespace", "vault", "--version", "0.1"], record_file)
    cr.record(["kubectl", "apply", "-f", "charts/infra_services_charts/services_monitoring/alerts_cm.yaml",
               "--namespace", "monitoring"], record_file)
    cr.record(["helm", "upgrade", "-i", "vault", "hashicorp/vault", "--namespace", "vault", "--version", "0.2"], record_file)
    cr.record(["kubectl", "apply", "-f", "/tmp/vault-secrets-vault.yaml", "--namespace", "vault"], record_file)
    commands = cr.ordered(record_file)
    assert [c["kind"] for c in commands] == ["helm", "kubectl"]
    assert "0.2" in commands[0]["args"]


def test_the_recorder_sees_commands_started_through_subprocess(record_file):
    with cr.CommandRecorder(record_file):
        subprocess.run([sys.executable, "-c", "pass", "helm", "upgrade"], check=True)
        try:
            subprocess.run(["helm", "upgrade", "-i", "x", "repo/x", "--namespace", "ns"], capture_output=True)
        except FileNotFoundError:
            pass
    assert [c["args"][:4] for c in cr.ordered(record_file)] == [["helm", "upgrade", "-i", "x"]]
    assert subprocess.Popen.__init__ is not None


def _operator(tmp_path):
    operator = object.__new__(ido.InfrastructureDeploymentOperator)
    operator.customer = "acme"
    operator.cloud_provider = "gcp"
    operator.terraform_state = "remote"
    operator.bi_tool = "superset"
    operator.written_files = []
    operator.working_dir = str(tmp_path / "repo")
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"config": {"domain_name": "data.example.com"}}))
    operator.state_file = str(state)
    operator.dry_run = False
    return operator


def test_readme_points_values_at_this_repository(record_file, tmp_path):
    cr.record(["helm", "upgrade", "-i", "traefik-ingress", "traefik/traefik", "--version", "43.0.0",
               "--namespace", "traefik-ingress", "--values", "charts/infra_services_charts/traefik_lb/values.yaml",
               "--kubeconfig", "/tmp/kc"], record_file)
    cr.record(["helm", "upgrade", "-i", "data-streaming", "charts/data_services_charts/data_streaming/seatunnel",
               "--namespace", "data-streaming", "--values", "charts/data_services_charts/data_streaming/values.yaml"],
              record_file)
    text = _operator(tmp_path).render_readme()
    assert "# acme: fast2.dev deployment files" in text and "`data.example.com`" in text
    assert "--values k8s-infrastructure-services-deployment/traefik_lb/values.yaml" in text
    assert "--values k8s-data-platform-services-deployment/data_streaming/values.yaml" in text
    assert text.index("### Infrastructure services") < text.index("### Data services")
    assert "--kubeconfig kubeconfig.yaml" in text and "/tmp/kc" not in text
    assert "python cli.py --from-repo" in text


def test_readme_without_recorded_commands_says_how_to_get_them(record_file, tmp_path):
    text = _operator(tmp_path).render_readme()
    assert "No commands were recorded" in text


def test_phase_6_writes_readme_and_dr(record_file, tmp_path):
    operator = _operator(tmp_path)
    Path(operator.working_dir).mkdir(parents=True)
    operator._copy_template_files()
    names = sorted(p.name for p in Path(operator.working_dir).iterdir())
    assert names == [".gitignore", "DR.md", "README.md", "decrypt_files.py", "encrypt_files.py"]

"""GCP Traefik binds the address 04-external-ip-traefik reserved, and the gate proves it."""
import importlib.util
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from cli import service_gates
from utils import readiness

PLATFORM_DIR = Path(__file__).resolve().parents[1]


class _NoMetadata:
    def add_deployment_record(self, record):
        pass


@pytest.fixture()
def module(monkeypatch):
    monkeypatch.chdir(PLATFORM_DIR)
    spec = importlib.util.spec_from_file_location(
        "traefik_lb", PLATFORM_DIR / "deployers/services/infra_services/4.0_traefik_lb.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _traefik(module, tmp_path, external_ip="34.88.9.138", dry_run=False):
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("")
    return module.TraefikIngress(
        chart_version="43.0.0", customer="acme", whitelisted_environment_ips=[],
        metadata_collector=_NoMetadata(), cloud_provider="gcp", domain_name="example.com",
        project_id="acme-project", kube_config_path=str(kubeconfig), external_ip=external_ip,
        dry_run=dry_run,
    )


def _gcloud(monkeypatch, module, stdout="", returncode=0):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr="denied")
    monkeypatch.setattr(module.subprocess, "run", run)
    return calls


def test_address_name_is_looked_up_by_the_reserved_ip(module, tmp_path, monkeypatch):
    calls = _gcloud(monkeypatch, module, stdout="acme-project-traefik-ext-ip\n")
    assert _traefik(module, tmp_path).reserved_address_name() == "acme-project-traefik-ext-ip"
    assert "--project=acme-project" in calls[0] and "--filter=address=34.88.9.138" in calls[0]


@pytest.mark.parametrize("stdout", ["", "a\nb\n"])
def test_ip_that_is_not_one_reserved_address_stops_the_deploy(module, tmp_path, monkeypatch, stdout):
    _gcloud(monkeypatch, module, stdout=stdout)
    with pytest.raises(ValueError, match="is not a reserved address"):
        _traefik(module, tmp_path).reserved_address_name()


def test_gcloud_failure_stops_the_deploy(module, tmp_path, monkeypatch):
    _gcloud(monkeypatch, module, returncode=1)
    with pytest.raises(RuntimeError, match="denied"):
        _traefik(module, tmp_path).reserved_address_name()


def test_missing_reserved_ip_stops_the_deploy(module, tmp_path):
    with pytest.raises(ValueError, match="external_ip_traefik.txt"):
        _traefik(module, tmp_path, external_ip="").reserved_address_name()


def test_gcp_values_name_the_reserved_address(module, tmp_path, monkeypatch):
    _gcloud(monkeypatch, module, stdout="acme-project-traefik-ext-ip\n")
    traefik = _traefik(module, tmp_path)
    traefik.values_path = str(tmp_path / "values.yaml")
    traefik.render_values_file()
    import yaml
    service = yaml.safe_load(Path(traefik.values_path).read_text())["service"]
    assert service["annotations"] == {"networking.gke.io/load-balancer-ip-addresses": "acme-project-traefik-ext-ip"}


def _gate(monkeypatch, live_ips, cloud_provider="gcp", external_ip="34.88.9.138"):
    """Run the gate while the load balancer reports ``live_ips`` one poll after another."""
    addresses = iter(live_ips)
    current = {"ip": next(addresses)}

    def poll(*args):
        current["ip"] = next(addresses, current["ip"])
        return current["ip"]
    monkeypatch.setattr(readiness, "wait_loadbalancer_ip", lambda *a, **k: current["ip"])
    monkeypatch.setattr(readiness, "loadbalancer_ip", poll)
    monkeypatch.setattr(readiness, "POLL_S", 0)
    monkeypatch.setattr(service_gates, "GATE_TIMEOUT_S", 0.2)
    service = SimpleNamespace(cloud_provider=cloud_provider, external_ip=external_ip)
    service_gates._gate_traefik(service, "traefik-ingress", None, lambda msg: None)


def test_gate_passes_on_the_reserved_ip(monkeypatch):
    _gate(monkeypatch, ["34.88.9.138"])


def test_gate_waits_while_the_load_balancer_moves_to_the_reserved_ip(monkeypatch):
    _gate(monkeypatch, ["34.88.2.200", "34.88.2.200", "34.88.9.138"])


@pytest.mark.parametrize("cloud_provider", ["gcp", "self-managed"])
def test_gate_fails_when_the_load_balancer_stays_on_another_ip(monkeypatch, cloud_provider):
    with pytest.raises(readiness.GateError, match="uses 34.88.2.200, waiting for the reserved IP 34.88.9.138"):
        _gate(monkeypatch, ["34.88.2.200"], cloud_provider=cloud_provider)


def test_gate_accepts_any_address_without_a_reserved_ip(monkeypatch):
    _gate(monkeypatch, ["203.0.113.7"], cloud_provider="aws", external_ip=None)


@pytest.mark.parametrize("live_ip, warns", [("34.88.2.200", True), ("34.88.9.138", False), (None, False)])
def test_upgrade_warns_before_moving_the_load_balancer(monkeypatch, capsys, live_ip, warns):
    from cli.main import DeploymentManager
    monkeypatch.setattr(readiness, "loadbalancer_ip", lambda ns, kc: live_ip)
    wizard = SimpleNamespace(state=SimpleNamespace(config={"infra_external_ip": "34.88.9.138"}, kubeconfig_path="kc"))
    DeploymentManager._warn_traefik_address_move(wizard, "traefik-ingress")
    out = capsys.readouterr().out
    assert ("moves it to 34.88.9.138" in out) is warns


@pytest.mark.parametrize("live_ip, warns", [("34.88.2.200", True), ("34.88.9.138", False), (None, False)])
def test_deployer_logs_when_the_load_balancer_will_move(module, tmp_path, monkeypatch, caplog, live_ip, warns):
    traefik = _traefik(module, tmp_path)
    seen = {}

    def live(namespace, kubeconfig):
        seen.update(namespace=namespace, kubeconfig=kubeconfig)
        return live_ip
    monkeypatch.setattr(module, "loadbalancer_ip", live)
    traefik.warn_if_address_moves()
    assert seen == {"namespace": "traefik-ingress", "kubeconfig": str(tmp_path / "kubeconfig")}
    assert ("moves from 34.88.2.200 to the reserved IP 34.88.9.138" in caplog.text) is warns


def test_load_balancer_address_skips_empty_endpoints(monkeypatch):
    services = [
        {"spec": {"type": "ClusterIP"}},
        {"spec": {"type": "LoadBalancer"}, "status": {"loadBalancer": {"ingress": [{}, {"ip": "34.88.9.138"}]}}},
    ]
    monkeypatch.setattr(readiness, "items", lambda args, kc: services)
    assert readiness.loadbalancer_ip("traefik-ingress", None) == "34.88.9.138"

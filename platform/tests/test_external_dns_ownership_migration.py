"""ExternalDNS deployer: ownership records move to the TXT prefix before the chart upgrade."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import yaml

from utils import dns_ownership

PLATFORM_DIR = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "external_dns_deployer", PLATFORM_DIR / "deployers/services/infra_services/3.0_external_dns.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
ExternalDNS = next(v for v in vars(module).values() if isinstance(v, type) and hasattr(v, "_migrate_txt_ownership"))


def _deployer(provider, dry_run=False, config=None):
    deployer = ExternalDNS.__new__(ExternalDNS)
    deployer.dry_run = dry_run
    deployer.dns_provider = provider
    deployer.dns_zone = "data.example.com"
    deployer.domain_name = "example.com"
    deployer.project_id = "acme-project"
    deployer.kube_config = "/tmp/kubeconfig"
    deployer.external_dns_domain_filters = ["example.com"]
    deployer.state = SimpleNamespace(config=config or {})
    return deployer


def test_chart_values_use_the_record_type_prefix():
    text = (PLATFORM_DIR / "charts/infra_services_charts/external_dns/template_values.yaml").read_text()
    line = next(l for l in text.splitlines() if l.startswith("txtPrefix:"))
    assert yaml.safe_load(line)["txtPrefix"] == dns_ownership.TXT_PREFIX


def test_google_zone_is_migrated_with_the_domain_filters(monkeypatch):
    calls = {}
    monkeypatch.setattr(dns_ownership, "GoogleCloudDns", lambda project, domain: ("gcp", project, domain))
    monkeypatch.setattr(dns_ownership, "wanted_hosts", lambda kubeconfig: {"kc": kubeconfig})
    monkeypatch.setattr(dns_ownership, "migrate", lambda dns, wanted, owner, domains: calls.update(
        dns=dns, wanted=wanted, owner=owner, domains=domains) or [])
    _deployer("google")._migrate_txt_ownership()
    assert calls == {"dns": ("gcp", "acme-project", "data.example.com"), "wanted": {"kc": "/tmp/kubeconfig"},
                     "owner": "external-dns", "domains": ["example.com"]}


def test_cloudflare_uses_the_token_from_state(monkeypatch):
    seen = {}
    monkeypatch.setattr(dns_ownership, "CloudflareDns", lambda token, domain: seen.update(token=token) or "cf")
    monkeypatch.setattr(dns_ownership, "wanted_hosts", lambda kubeconfig: {})
    monkeypatch.setattr(dns_ownership, "migrate", lambda *a, **k: [])
    _deployer("cloudflare", config={"secrets_dns_api_token": "tok"})._migrate_txt_ownership()
    assert seen == {"token": "tok"}


def test_dry_run_and_other_providers_change_nothing(monkeypatch):
    monkeypatch.setattr(dns_ownership, "migrate", lambda *a, **k: (_ for _ in ()).throw(AssertionError("migrated")))
    _deployer("google", dry_run=True)._migrate_txt_ownership()
    _deployer("pdns")._migrate_txt_ownership()


def test_migration_runs_before_the_chart_upgrade(monkeypatch):
    order = []
    deployer = _deployer("google")
    deployer.customer, deployer.deployment_environment = "acme", "infrastructure"
    for name in ("_publish_dns_secrets_to_vault", "render_values_file"):
        monkeypatch.setattr(deployer, name, lambda: None)
    monkeypatch.setattr(deployer, "_migrate_txt_ownership", lambda: order.append("migrate"))
    monkeypatch.setattr(deployer, "deploy_service", lambda **k: order.append("helm"))
    monkeypatch.setattr(deployer, "get_deployed_app_version", lambda *a: "v0.24.0")
    for attr in ("chart_repo_name", "chart_repo", "deployment_name", "chart_name", "chart_version",
                 "namespace", "values_path", "app_name", "cloud_provider"):
        setattr(deployer, attr, attr)
    deployer.metadata_collector = SimpleNamespace(add_deployment_record=lambda record: None)
    deployer.run()
    assert order == ["migrate", "helm"]


def test_migration_failure_does_not_stop_the_chart_upgrade(monkeypatch):
    order = []
    deployer = _deployer("google")
    deployer.customer, deployer.deployment_environment = "acme", "infrastructure"
    for name in ("_publish_dns_secrets_to_vault", "render_values_file"):
        monkeypatch.setattr(deployer, name, lambda: None)

    def broken():
        raise RuntimeError("gcloud not found")

    monkeypatch.setattr(deployer, "_migrate_txt_ownership", broken)
    monkeypatch.setattr(deployer, "deploy_service", lambda **k: order.append("helm"))
    monkeypatch.setattr(deployer, "get_deployed_app_version", lambda *a: "v0.24.0")
    for attr in ("chart_repo_name", "chart_repo", "deployment_name", "chart_name", "chart_version",
                 "namespace", "values_path", "app_name", "cloud_provider"):
        setattr(deployer, attr, attr)
    deployer.metadata_collector = SimpleNamespace(add_deployment_record=lambda record: None)
    deployer.run()
    assert order == ["helm"]

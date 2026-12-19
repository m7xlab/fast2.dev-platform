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


def _render(tmp_path, monkeypatch, txt_prefix):
    monkeypatch.chdir(PLATFORM_DIR)
    deployer = _deployer("google")
    deployer.txt_prefix = txt_prefix
    deployer.chart_name, deployer.chart_repo, deployer.chart_version = "external-dns", "repo", "1.0.0"
    deployer.external_dns_k8s_sa = "sa@acme-project.iam.gserviceaccount.com"
    deployer.customer, deployer.customer_main_domain, deployer.cloud_provider = "acme", "acme.example.com", "gcp"
    deployer.dns_extra_args, deployer.dns_policy = [], "upsert-only"
    deployer.size, deployer.platform_environment = {}, "development"
    deployer.render_template_values_path = "charts/infra_services_charts/external_dns/template_values.yaml"
    deployer.values_path = str(tmp_path / "values.yaml")
    deployer.render_values_file()
    return yaml.safe_load((tmp_path / "values.yaml").read_text())


def test_rendered_values_carry_the_record_type_prefix(tmp_path, monkeypatch):
    assert _render(tmp_path, monkeypatch, dns_ownership.TXT_PREFIX)["txtPrefix"] == "extdns-%{record_type}."


def test_rendered_values_without_a_prefix_keep_the_old_format(tmp_path, monkeypatch):
    assert _render(tmp_path, monkeypatch, None)["txtPrefix"] is None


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


def test_dry_run_changes_nothing(monkeypatch):
    monkeypatch.setattr(dns_ownership, "migrate", lambda *a, **k: (_ for _ in ()).throw(AssertionError("migrated")))
    _deployer("google", dry_run=True)._migrate_txt_ownership()


def test_other_providers_raise_so_the_running_prefix_is_kept(monkeypatch):
    import pytest

    monkeypatch.setattr(dns_ownership, "migrate", lambda *a, **k: (_ for _ in ()).throw(AssertionError("migrated")))
    with pytest.raises(RuntimeError, match="not available for provider 'pdns'"):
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


def _run_with_migration(monkeypatch, migrate, live_prefix):
    seen = {}
    deployer = _deployer("google")
    deployer.customer, deployer.deployment_environment = "acme", "infrastructure"
    monkeypatch.setattr(deployer, "_publish_dns_secrets_to_vault", lambda: None)
    monkeypatch.setattr(deployer, "render_values_file", lambda: seen.update(prefix=deployer.txt_prefix))
    monkeypatch.setattr(deployer, "_migrate_txt_ownership", migrate)
    monkeypatch.setattr(deployer, "_live_txt_prefix", lambda: live_prefix)
    monkeypatch.setattr(deployer, "deploy_service", lambda **k: seen.update(helm=True))
    monkeypatch.setattr(deployer, "get_deployed_app_version", lambda *a: "v0.24.0")
    for attr in ("chart_repo_name", "chart_repo", "deployment_name", "chart_name", "chart_version",
                 "namespace", "values_path", "app_name", "cloud_provider"):
        setattr(deployer, attr, attr)
    deployer.metadata_collector = SimpleNamespace(add_deployment_record=lambda record: None)
    deployer.run()
    return seen


def _broken():
    raise RuntimeError("gcloud not found")


def test_successful_migration_deploys_the_new_prefix(monkeypatch):
    assert _run_with_migration(monkeypatch, lambda: None, None) == {"prefix": dns_ownership.TXT_PREFIX, "helm": True}


def test_failed_migration_keeps_the_old_format_of_the_running_release(monkeypatch):
    assert _run_with_migration(monkeypatch, _broken, None) == {"prefix": None, "helm": True}


def test_failed_migration_keeps_an_already_migrated_prefix(monkeypatch):
    seen = _run_with_migration(monkeypatch, _broken, dns_ownership.TXT_PREFIX)
    assert seen == {"prefix": dns_ownership.TXT_PREFIX, "helm": True}


def test_live_prefix_is_new_when_nothing_is_installed(monkeypatch):
    monkeypatch.setattr(module.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=1, stdout="", stderr="Error: release: not found"))
    deployer = _deployer("google")
    deployer.deployment_name, deployer.namespace = "external-dns", "external-dns"
    assert deployer._live_txt_prefix() == dns_ownership.TXT_PREFIX


def test_live_prefix_is_read_from_the_release_values(monkeypatch):
    monkeypatch.setattr(module.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout='{"txtOwnerId": "external-dns", "txtPrefix": null}', stderr=""))
    deployer = _deployer("google")
    deployer.deployment_name, deployer.namespace = "external-dns", "external-dns"
    assert deployer._live_txt_prefix() is None


def test_unreadable_release_keeps_the_old_format(monkeypatch):
    deployer = _deployer("google")
    deployer.deployment_name, deployer.namespace = "external-dns", "external-dns"
    monkeypatch.setattr(module.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=1, stdout="", stderr="Kubernetes cluster unreachable"))
    assert deployer._live_txt_prefix() is None
    monkeypatch.setattr(module.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="not json", stderr=""))
    assert deployer._live_txt_prefix() is None

    def missing(*a, **k):
        raise FileNotFoundError("helm")

    monkeypatch.setattr(module.subprocess, "run", missing)
    assert deployer._live_txt_prefix() is None

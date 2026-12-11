"""The governance post-deploy Job is told the environment's real warehouse, not a BigQuery default."""
import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "deployers/services/data_services/7.0_data_governance.py"
_spec = importlib.util.spec_from_file_location("governance_deployer", _PATH)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def _deployer(tmp_path, **overrides):
    d = mod.DataGovernanceDeployer.__new__(mod.DataGovernanceDeployer)
    attrs = dict(data_governance_extra_chart_name="raw", data_governance_extra_chart_repo="r", data_governance_extra_chart_version="1",
                 namespace="data-governance", customer="data", domain_name="fast2.dev", cloud_provider="self-managed",
                 dns_provider="cloudflare", ingress_host="h", oauth_realm_url="https://login/realms/data/.well-known/openid-configuration",
                 data_governance_deployment_name="dg", app_name="dg", data_governance_app_version="1", bi_system=None,
                 data_replication_default_destination_type=None, vault_secrets="{}",
                 data_governance_extra_values_path=str(tmp_path / "values.yaml"),
                 data_governance_extra_render_template_values_path=str(tmp_path / "template.yaml"))
    attrs.update(overrides)
    for k, v in attrs.items():
        setattr(d, k, v)
    return d


def _rendered_context(d, monkeypatch):
    seen = {}
    monkeypatch.setattr(d, "render_template", lambda tpl, out, ctx: seen.update(ctx) or True, raising=False)
    d.render_extra_values_file()
    return seen


@pytest.mark.parametrize("dwh", ["motherduck", "snowflake", "postgres", "bigquery"])
def test_rendered_job_gets_the_configured_warehouse(dwh, monkeypatch, tmp_path):
    ctx = _rendered_context(_deployer(tmp_path, data_replication_default_destination_type=dwh), monkeypatch)
    assert ctx["data_replication_default_destination_type"] == dwh


def test_value_resolved_from_vault_is_kept_for_rendering():
    src = _PATH.read_text()
    run = src[src.index("    def run(self):"):]
    assert "self.data_replication_default_destination_type = data_replication_default_destination_type" in run
    assert run.index("self.data_replication_default_destination_type = data_replication_default_destination_type") < run.index("self.render_extra_values_file(")


def test_installer_passes_the_warehouse_to_governance():
    main = (Path(__file__).resolve().parents[1] / "cli/main.py").read_text()
    block = main[main.index('if service_file == "7.0_data_governance":'):]
    block = block[:block.index("if service_file ==", 10)]
    assert "params['data_replication_default_destination_type']" in block
    assert "secrets_data_warehouse_platform" in block

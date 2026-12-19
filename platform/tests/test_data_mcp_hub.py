"""MCP hub deployer: backend detection, role restrictions and rendered gateway config."""
import argparse
import importlib.util
import json
import os
from pathlib import Path

import pytest
import yaml

PLATFORM_DIR = Path(__file__).resolve().parents[1]


class _NoMetadata:
    def add_deployment_record(self, record):
        pass


def _configured_airbyte_mcp_version():
    config = json.loads((PLATFORM_DIR / "cli/config/data_services_config.json").read_text())
    return config["data_services"]["13.0_data_mcp_hub"]["airbyte_mcp_version"]


@pytest.fixture()
def module(monkeypatch):
    monkeypatch.chdir(PLATFORM_DIR)
    spec = importlib.util.spec_from_file_location(
        "data_mcp_hub_deployer", PLATFORM_DIR / "deployers/services/data_services/13.0_data_mcp_hub.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _cli_args(tmp_path, **extra):
    kubeconfig = tmp_path / "kubeconfig.yaml"
    kubeconfig.write_text("")
    return argparse.Namespace(
        chart_version="1.0.0", customer="acme", metadata_collector=_NoMetadata(),
        cloud_provider="gcp", domain_name="example.com", cluster_name=None,
        kube_config_path=str(kubeconfig), environment="development", dry_run=True, **extra,
    )


@pytest.fixture()
def hub(module, tmp_path):
    args = _cli_args(tmp_path, airbyte_mcp_version=_configured_airbyte_mcp_version())
    deployer = module.PlatformMcpHub.from_cli_args(args)
    deployer.values_path = str(tmp_path / "values.yaml")
    return deployer


def _render(hub, deployed):
    hub._find_service = lambda spec: (spec.get("service") or "svc") if spec["namespace"] in deployed else None
    targets = hub.detect_backends()
    hub.render_values(targets)
    with open(hub.values_path) as f:
        return targets, yaml.safe_load(f)


def test_only_deployed_backends_are_exposed(hub):
    targets, values = _render(hub, {"data-control-plane", "monitoring"})
    assert [t["name"] for t in targets] == ["controlplane", "grafana", "kubernetes"]
    assert values["grafana"]["enabled"] is True
    assert values["airbyte"]["enabled"] is False
    assert values["argo"]["enabled"] is False


def test_gateway_config_uses_keycloak_and_passthrough(hub):
    _, values = _render(hub, {"data-control-plane", "data-replication", "data-cicd-workflows"})
    route = values["gateway"]["config"]["binds"][0]["listeners"][0]["routes"][0]
    auth = route["policies"]["mcpAuthentication"]
    assert auth["issuer"] == "https://login.acme.example.com/realms/acme"
    assert auth["audiences"] == ["data-mcp-hub-fast2dev-data-platform"]
    assert auth["resourceMetadata"]["resource"] == "https://data-mcp-hub.acme.example.com/mcp"
    by_name = {t["name"]: t for t in route["backends"][0]["mcp"]["targets"]}
    assert by_name["controlplane"]["policies"]["backendAuth"] == {"passthrough": {}}
    assert "file" in by_name["argo"]["policies"]["backendAuth"]["key"]["value"]
    assert by_name["argo"]["openapi"]["schema"]["file"] == "/config/argo-openapi.json"
    assert "backendAuth" not in by_name["kubernetes"]["policies"]
    assert all(t["policies"]["http"]["requestTimeout"] == "300s" for t in by_name.values())


def test_role_restrictions_cover_shared_identity_backends(hub):
    _, values = _render(hub, {"data-replication", "data-cicd-workflows"})
    rules = [r["require"] for r in values["gateway"]["config"]["binds"][0]["listeners"][0]["routes"][0]
             ["policies"]["mcpAuthorization"]["rules"]]
    assert len(rules) == 4
    assert '"kubernetes"' in rules[1] and '"User"' not in rules[1]
    assert '"airbyte"' in rules[2] and '"argo"' in rules[2] and '"Viewer"' not in rules[2]


def test_destroy_tools_need_the_admin_role(hub):
    _, values = _render(hub, {"data-replication", "data-cicd-workflows"})
    rule = values["gateway"]["config"]["binds"][0]["listeners"][0]["routes"][0][
        "policies"]["mcpAuthorization"]["rules"][-1]["require"]
    for tool in ("airbyte/permanently_delete_cloud_connection", "airbyte/permanently_delete_cloud_source",
                 "airbyte/permanently_delete_cloud_destination", "argo/stop_workflow", "argo/terminate_workflow"):
        assert f'"{tool}"' in rule
    assert '"User"' not in rule and '"Admin"' in rule
    assert "create_connection_on_cloud" not in rule and "submit_workflow" not in rule


def test_destroy_rule_lists_only_deployed_backends(hub):
    _, values = _render(hub, {"data-control-plane"})
    rules = [r["require"] for r in values["gateway"]["config"]["binds"][0]["listeners"][0]["routes"][0]
             ["policies"]["mcpAuthorization"]["rules"]]
    assert not any("permanently_delete" in r or "terminate_workflow" in r for r in rules)


def test_development_profile_sizes_gateway(hub):
    _, values = _render(hub, {"data-control-plane"})
    assert values["gateway"]["replicas"] == 1


def test_no_backends_is_an_error(hub):
    hub.backend_catalog.pop("kubernetes")
    hub._find_service = lambda spec: None
    with pytest.raises(RuntimeError):
        hub.detect_backends()


def test_authorization_server_metadata_is_served_without_issuer_parameter_claim(hub):
    import json
    _, values = _render(hub, {"data-control-plane"})
    route = values["gateway"]["config"]["binds"][0]["listeners"][0]["routes"][1]
    assert route["matches"] == [{"path": {"exact": "/.well-known/oauth-authorization-server/mcp"}}]
    metadata = json.loads(route["policies"]["directResponse"]["body"])
    assert metadata["issuer"] == "https://data-mcp-hub.acme.example.com/mcp"
    assert metadata["authorization_endpoint"].startswith("https://login.acme.example.com/realms/acme/")
    assert metadata["registration_endpoint"].endswith("/mcp/client-registration")
    assert "authorization_response_iss_parameter_supported" not in metadata


def test_resources_are_named_after_the_release(hub):
    targets, values = _render(hub, {"monitoring", "data-replication"})
    assert values["fullnameOverride"] == hub.deployment_name == "data-mcp-hub"
    assert hub.namespace == "data-mcp-hub"
    local = [t["url"] for t in targets if t["name"] in ("grafana", "airbyte", "kubernetes")]
    assert local and all("//data-mcp-hub-" in url and ".data-mcp-hub.svc" in url for url in local)


def test_superset_is_left_out_when_no_bi_tool_is_installed(hub):
    hub.bi_enabled = False
    targets, _ = _render(hub, {"data-control-plane", "data-analysis"})
    assert "superset" not in [t["name"] for t in targets]


def test_superset_is_exposed_when_bi_is_deployed(hub):
    targets, _ = _render(hub, {"data-control-plane", "data-analysis"})
    assert "superset" in [t["name"] for t in targets]


def _hub_without_version(module, tmp_path):
    hub = module.PlatformMcpHub.from_cli_args(_cli_args(tmp_path))
    hub.values_path = str(tmp_path / "values.yaml")
    return hub


def test_airbyte_backend_needs_the_airbyte_mcp_version(module, tmp_path):
    with pytest.raises(ValueError, match="airbyte_mcp_version"):
        _render(_hub_without_version(module, tmp_path), {"data-control-plane", "data-replication"})


def test_without_the_airbyte_backend_the_chart_default_tag_stays(module, tmp_path):
    _, values = _render(_hub_without_version(module, tmp_path), {"data-control-plane", "monitoring"})
    assert values["airbyte"]["enabled"] is False
    assert "image" not in values["airbyte"]


def test_airbyte_image_tag_comes_from_the_installer_config(hub):
    _, values = _render(hub, {"data-control-plane", "data-replication"})
    assert values["airbyte"]["enabled"] is True
    assert values["airbyte"]["image"]["tag"] == _configured_airbyte_mcp_version()


def test_installer_config_matches_the_released_airbyte_mcp_image():
    services = yaml.safe_load((PLATFORM_DIR.parent / "services.yaml").read_text())
    entry = next(s for s in services["services"] if s["slug"] == "airbyte-mcp")
    assert _configured_airbyte_mcp_version() == entry["version"]

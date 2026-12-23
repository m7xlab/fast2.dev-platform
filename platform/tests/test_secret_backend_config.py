"""HashiCorp Vault is the only secret backend: configuration, state and render contexts."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from jinja2 import Environment, meta, select_autoescape

from cli.config import load_config_from_file
from cli.main import DeploymentManager

PLATFORM_DIR = Path(__file__).resolve().parents[1]
CHARTS = PLATFORM_DIR / "charts"
EXAMPLES = sorted((PLATFORM_DIR / "cli").glob("deployment_configuration_*_example.yaml"))

# Variables the deployers no longer put into any render context.
REMOVED_CONTEXT_VARIABLES = {
    "method", "local_postgresql", "project_slug", "slug", "vault_project_id",
}
# Parked feature with its own deployer; not part of the CLI deployment order.
PARKED_TEMPLATE_DIRS = ("data_services_charts/data_lakehouse/",)
HELM_ESCAPED_TEMPLATES = {
    "infra_services_charts/cert_manager/template_values.yaml": ("infra_services/2.0_cert_manager.py", "CertManager"),
    "infra_services_charts/traefik_lb/template_values.yaml": ("infra_services/4.0_traefik_lb.py", "TraefikIngress"),
}


def _write_config(tmp_path, vault_method=None):
    secrets = {"data_analysis_platform": "*superset", "git_provider": "*github"}
    if vault_method is not None:
        secrets["vault_method"] = vault_method
    path = tmp_path / "deployment_configuration.yaml"
    path.write_text(yaml.safe_dump({"secrets": secrets}))
    return str(path)


def _state(**config):
    return SimpleNamespace(config=config, save_state=lambda *args: None)


def test_config_without_vault_method_loads(tmp_path):
    config = load_config_from_file(_write_config(tmp_path))
    assert config["secrets_data_analysis_platform"] == "superset"
    assert "secrets_vault_method" not in config


def test_config_with_local_vault_is_accepted_and_ignored(tmp_path):
    config = load_config_from_file(_write_config(tmp_path, "*local_vault"))
    assert config["secrets_git_provider"] == "github"
    assert "secrets_vault_method" not in config


@pytest.mark.parametrize("stored", [{}, {"secrets_vault_method": "local_vault"}, {"secrets_vault_method": ""}])
def test_state_with_a_stale_vault_method_keeps_working(stored):
    manager = DeploymentManager(_state(customer="acme", **stored))
    assert manager.state.config["customer"] == "acme"


@pytest.mark.parametrize("example", EXAMPLES, ids=[path.name for path in EXAMPLES])
def test_example_configs_do_not_offer_a_vault_method(example):
    assert "vault_method" not in example.read_text()
    assert "secrets_vault_method" not in load_config_from_file(str(example))


def test_service_configs_have_no_method_parameter():
    with open(PLATFORM_DIR / "cli/config/infrastructure_services_config.json") as f:
        infra = json.load(f)["infrastructure_services"]
    with open(PLATFORM_DIR / "cli/config/data_services_config.json") as f:
        data = json.load(f)["data_services"]
    for name, service in {**infra, **data}.items():
        assert "method" not in service.get("required_params", []), name
    secret_operator = infra["1.0_secret_operator"]
    assert "chart_versions" not in secret_operator
    assert secret_operator["chart_version"] and secret_operator["hc_vault_chart_version"]


def test_secret_operator_params_carry_both_chart_versions(tmp_path):
    with open(PLATFORM_DIR / "cli/config/infrastructure_services_config.json") as f:
        service_config = json.load(f)["infrastructure_services"]["1.0_secret_operator"]
    state = SimpleNamespace(
        config={"customer": "acme", "domain_name": "example.com", "platform_environment": "development"},
        kubeconfig_path=str(tmp_path / "kubeconfig.yaml"),
    )
    params = DeploymentManager(state, dry_run=True)._prepare_service_parameters(
        "1.0_secret_operator", service_config, {}
    )
    assert params["chart_version"] == service_config["chart_version"]
    assert params["hc_vault_chart_version"] == service_config["hc_vault_chart_version"]
    assert params["namespace"] == "vault"
    assert params["domain_name"] == "example.com"
    assert params["kube_config_path"] == state.kubeconfig_path
    assert params["dry_run"] is True
    assert "method" not in params


def _template_source(path: Path) -> str:
    source = path.read_text()
    relative = path.relative_to(CHARTS).as_posix()
    if relative in HELM_ESCAPED_TEMPLATES:
        module_file, class_name = HELM_ESCAPED_TEMPLATES[relative]
        spec = importlib.util.spec_from_file_location(
            f"escape_{Path(module_file).stem}", PLATFORM_DIR / "deployers/services" / module_file
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        source = getattr(module, class_name)._escape_helm_template_syntax(source)
    return source


def test_templates_do_not_need_removed_context_variables():
    env = Environment(autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False))
    templates = [
        path for path in sorted(CHARTS.rglob("template*"))
        if path.is_file() and not path.relative_to(CHARTS).as_posix().startswith(PARKED_TEMPLATE_DIRS)
    ]
    assert templates
    offenders = {}
    for path in templates:
        needed = meta.find_undeclared_variables(env.parse(_template_source(path)))
        if needed & REMOVED_CONTEXT_VARIABLES:
            offenders[path.relative_to(CHARTS).as_posix()] = sorted(needed & REMOVED_CONTEXT_VARIABLES)
    assert offenders == {}

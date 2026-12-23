"""The control plane reaches Airflow through the in-cluster API service, on every install."""
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader, meta, select_autoescape

PLATFORM_DIR = Path(__file__).resolve().parents[1]
CHARTS = PLATFORM_DIR / "charts" / "data_services_charts"
CHART = CHARTS / "data_control_plane"
API_URL = "http://data-orchestration-api-server.data-orchestration.svc.cluster.local:8080"


def _rendered_values() -> dict:
    env = Environment(autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False), loader=FileSystemLoader(str(CHARTS)), keep_trailing_newline=True)
    name = "data_control_plane/template_values.yaml.j2"
    names = meta.find_undeclared_variables(env.parse(env.loader.get_source(env, name)[0]))
    context = {key: "" for key in names if key != "data_orchestrator_api_url"}
    context.update(customer="acme", domain_name="example.com", finops={})
    return yaml.safe_load(env.get_template(name).render(**context))


def test_installer_values_point_the_api_at_the_in_cluster_service():
    values = _rendered_values()
    assert values["dataOrchestratorApiUrl"] == API_URL
    assert values["dataOrchestratorBaseUrl"] == "https://airflow.acme.example.com/auth/login/Fast2.Dev-SSO?next="


def test_deployer_does_not_override_the_api_address():
    source = (PLATFORM_DIR / "deployers/services/data_services/12.0_control_plane.py").read_text()
    assert "data_orchestrator_api_url" not in source


def test_chart_defaults_to_the_in_cluster_service():
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    assert values["dataOrchestratorApiUrl"] == API_URL
    assert values["dataOrchestratorBaseUrl"] == ""


def test_configmap_maps_the_api_address():
    configmap = (CHART / "templates" / "configmap.yaml").read_text()
    assert (f'  DATA_ORCHESTRATOR_API_URL: {{{{ .Values.dataOrchestratorApiUrl | default "{API_URL}" | quote }}}}\n'
            in configmap)
    assert "  DATA_ORCHESTRATOR_BASE_URL: {{ .Values.dataOrchestratorBaseUrl | quote }}\n" in configmap


def test_airflow_does_not_emit_per_task_metric_names():
    template = (CHARTS / "data_orchestration" / "template_values.yaml").read_text()
    lines = template.splitlines()
    index = lines.index("    legacy_names_on: 'False'")
    assert lines[index - 1] == "  metrics:"

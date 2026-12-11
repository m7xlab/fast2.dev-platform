"""Console links follow the environment: warehouse console per warehouse, GCP only on GCP, Argo in its namespace."""
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader, meta, select_autoescape

CHARTS = Path(__file__).resolve().parents[1] / "charts" / "data_services_charts"
NAME = "data_control_plane/template_values.yaml.j2"


def _urls(**overrides) -> dict:
    env = Environment(loader=FileSystemLoader(str(CHARTS)), keep_trailing_newline=True, autoescape=select_autoescape())
    names = meta.find_undeclared_variables(env.parse(env.loader.get_source(env, NAME)[0]))
    context = {key: "" for key in names}
    context.update(customer="acme", domain_name="example.com", finops={}, project_id="p1", bq_project_id="bq1")
    context.update(overrides)
    return yaml.safe_load(env.get_template(NAME).render(**context))["iframeUrls"]


def test_self_managed_motherduck_links_motherduck_and_no_gcp():
    urls = _urls(cloud_provider="self-managed", dwh_type="motherduck")
    assert urls["warehouseConsole"] == "https://app.motherduck.com/"
    assert urls["gcpConsole"] == "" and urls["bigqueryConsole"] == ""


def test_gcp_bigquery_keeps_project_scoped_consoles():
    urls = _urls(cloud_provider="gcp", dwh_type="bigquery")
    assert urls["bigqueryConsole"] == "https://console.cloud.google.com/bigquery?project=bq1"
    assert urls["gcpConsole"] == "https://console.cloud.google.com/welcome?project=p1"
    assert urls["warehouseConsole"] == ""


@pytest.mark.parametrize("cloud", ["self-managed", "aws", "azure"])
def test_gcp_console_only_on_gcp(cloud):
    assert _urls(cloud_provider=cloud, dwh_type="snowflake")["gcpConsole"] == ""


def test_argo_opens_the_platform_namespace():
    assert _urls()["argoWorkflows"].endswith("redirect=https://workflows.acme.example.com/workflows/data-cicd-workflows")


def test_configmap_has_no_gcp_fallbacks():
    configmap = (CHARTS / "data_control_plane" / "templates" / "configmap.yaml").read_text()
    assert "console.cloud.google.com" not in configmap
    assert "WAREHOUSE_CONSOLE_URL: {{ .Values.iframeUrls.warehouseConsole" in configmap


def test_control_plane_knows_the_cloud_provider():
    env = Environment(loader=FileSystemLoader(str(CHARTS)), keep_trailing_newline=True, autoescape=select_autoescape())
    names = meta.find_undeclared_variables(env.parse(env.loader.get_source(env, NAME)[0]))
    context = {key: "" for key in names}
    context.update(customer="acme", domain_name="example.com", finops={}, cloud_provider="oracle", dwh_type="snowflake")
    values = yaml.safe_load(env.get_template(NAME).render(**context))
    assert values["dwh"]["cloudProvider"] == "oracle"
    configmap = (CHARTS / "data_control_plane" / "templates" / "configmap.yaml").read_text()
    assert 'CLOUD_PROVIDER: {{ .Values.dwh.cloudProvider | default "" | quote }}' in configmap


def test_superset_registers_motherduck_at_deploy():
    values = (CHARTS / "data_analysis" / "superset" / "template_values.yaml").read_text()
    assert 'superset set-database-uri -d "$MOTHERDUCK_DATABASE" -u "duckdb:///md:$MOTHERDUCK_DATABASE"' in values
    assert "key: MOTHERDUCK_DATABASE" in values

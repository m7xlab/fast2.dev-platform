"""SeaTunnel gets the MotherDuck token from Vault as a pod env var, never in job config."""
from pathlib import Path

import jinja2
import yaml

CHART = Path(__file__).resolve().parent.parent / "charts" / "data_services_charts" / "data_streaming"


def _render(name, dwh_type):
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined,
                             autoescape=jinja2.select_autoescape(default_for_string=False, default=False))
    return yaml.safe_load(env.from_string((CHART / name).read_text()).render(dwh_type=dwh_type, namespace="data-streaming"))


def test_motherduck_token_reaches_the_engine_pods_from_a_vault_secret():
    env = {e["name"]: e for e in _render("template_values.yaml", "motherduck")["env"]}
    assert env["MOTHERDUCK_TOKEN"]["valueFrom"]["secretKeyRef"] == {
        "name": "data-streaming-sink-motherduck", "key": "MOTHERDUCK_TOKEN"}
    assert "GOOGLE_APPLICATION_CREDENTIALS" not in env


def test_motherduck_sink_secret_is_an_external_secret_from_the_warehouse_path():
    rendered = (CHART / "template_oauth2proxy_values.yaml").read_text()
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined,
                             autoescape=jinja2.select_autoescape(default_for_string=False, default=False))
    text = env.from_string(rendered).render(dwh_type="motherduck", namespace="data-streaming")
    assert "data-streaming-sink-motherduck" in text
    assert 'key: "data-platform-runner/motherduck-cloud-dwh-service-accounts"' in text
    assert "data-streaming-sink-bigquery" not in text


def test_bigquery_keeps_its_key_file_and_no_motherduck_token():
    env = {e["name"] for e in _render("template_values.yaml", "bigquery")["env"]}
    assert "GOOGLE_APPLICATION_CREDENTIALS" in env and "MOTHERDUCK_TOKEN" not in env

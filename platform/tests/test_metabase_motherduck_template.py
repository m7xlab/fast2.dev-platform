"""Metabase uses the glibc fast2.dev image with the DuckDB driver and an env token for MotherDuck."""
from pathlib import Path

import jinja2
import yaml

TEMPLATE = Path(__file__).resolve().parents[1] / "charts/data_services_charts/data_analysis/metabase/template_values.yaml"


def _render(dwh_type):
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined,
                             autoescape=jinja2.select_autoescape(default_for_string=False, default=False))
    return yaml.safe_load(env.from_string(TEMPLATE.read_text()).render(dwh_type=dwh_type, bi_app_version="v0.65.6"))


def test_motherduck_uses_the_fast2dev_metabase_image_and_env_token():
    values = _render("motherduck")
    assert values["image"]["repository"] == "docker.io/m7xlab/fast2dev-analysis-metabase"
    assert values["pluginsDirectory"] == "/plugins"
    assert values["extraInitContainers"] == []
    token = next(e for e in values["extraEnv"] if e["name"] == "MOTHERDUCK_TOKEN")
    assert token["valueFrom"]["secretKeyRef"] == {"name": "data-warehouse-motherduck-secrets", "key": "MOTHERDUCK_TOKEN"}


def test_other_warehouses_keep_the_upstream_image():
    values = _render("bigquery")
    assert values["image"]["repository"] == "metabase/metabase"
    assert values["image"]["tag"] == "v0.65.6"
    assert not any(e["name"] == "MOTHERDUCK_TOKEN" for e in values["extraEnv"])

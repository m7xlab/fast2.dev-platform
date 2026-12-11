"""IDE sessions start fast (pre-pulled images) and know the environment's warehouse and cloud."""
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader, meta, select_autoescape

PLATFORM_DIR = Path(__file__).resolve().parents[1]
CHARTS = PLATFORM_DIR / "charts" / "data_services_charts"
NAME = "data_modeling/template_values.yaml"


def _values(**overrides) -> dict:
    env = Environment(loader=FileSystemLoader(str(CHARTS)), keep_trailing_newline=True, autoescape=select_autoescape())
    names = meta.find_undeclared_variables(env.parse(env.loader.get_source(env, NAME)[0]))
    context = {key: "" for key in names}
    context.update(customer="acme", domain_name="example.com", customer_root_domain="acme.example.com",
                   data_modeling_app_name="docker.io/m7xlab/fast2dev-modeling-code-server", data_modeling_app_version="t1",
                   data_modeling_jlab_app_name="docker.io/m7xlab/fast2dev-modeling-jupyterlab", data_modeling_jlab_app_version="t2")
    context.update(overrides)
    return yaml.safe_load(env.get_template(NAME).render(**context))


def test_ide_pods_receive_warehouse_and_cloud():
    env = _values(dwh_type="motherduck", cloud_provider="self-managed")["singleuser"]["extraEnv"]
    assert env["DWH_TYPE"] == "motherduck"
    assert env["CLOUD_PROVIDER"] == "self-managed"


def test_bigquery_environment_keeps_its_flag():
    env = _values(dwh_type="bigquery", cloud_provider="gcp")["singleuser"]["extraEnv"]
    assert (env["DWH_TYPE"], env["CLOUD_PROVIDER"]) == ("bigquery", "gcp")


def test_images_are_pre_pulled_on_every_node():
    pre = _values(cloud_provider="gcp")["prePuller"]
    assert pre["hook"]["enabled"] is True and pre["hook"]["pullOnlyOnChanges"] is True
    assert pre["continuous"]["enabled"] is True
    assert pre["pullProfileListImages"] is True
    assert {(i["name"], i["tag"]) for i in pre["extraImages"].values()} == {
        ("nginxinc/nginx-unprivileged", "1.27-alpine"), ("busybox", "latest")}


def test_slow_first_start_is_not_killed():
    assert _values(cloud_provider="gcp")["singleuser"]["startTimeout"] == 900


def test_helm_waits_for_the_pre_pull():
    source = (PLATFORM_DIR / "deployers/services/data_services/6.0_data_modeling.py").read_text()
    assert '"--timeout", "20m"' in source


def test_installer_passes_the_warehouse_to_data_modeling():
    source = (PLATFORM_DIR / "cli/main.py").read_text()
    block = source[source.index('if service_file == "6.0_data_modeling":'):]
    block = block[:block.index('if service_file == "8.0_data_analysis":')]
    assert "params['dwh_type']" in block

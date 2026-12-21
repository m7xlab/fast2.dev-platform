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


def test_images_are_pre_pulled_in_the_background_without_blocking_deploys():
    pre = _values(cloud_provider="gcp")["prePuller"]
    assert pre["hook"]["enabled"] is False
    assert pre["continuous"]["enabled"] is True
    assert pre["pullProfileListImages"] is True
    assert {(i["name"], i["tag"]) for i in pre["extraImages"].values()} == {
        ("nginxinc/nginx-unprivileged", "1.30-alpine"), ("busybox", "1.38.0")}


def test_pre_pulled_init_image_is_the_one_the_init_containers_run():
    import re
    source = (PLATFORM_DIR / "charts/data_services_charts/data_modeling/template_values.yaml").read_text()
    used = set(re.findall(r"image: (busybox\S*)", source))
    pre = _values(cloud_provider="gcp")["prePuller"]["extraImages"]["working-dir-init"]
    assert used == {f"{pre['name']}:{pre['tag']}"}


def test_slow_first_start_is_not_killed():
    assert _values(cloud_provider="gcp")["singleuser"]["startTimeout"] == 900


def test_installer_passes_the_warehouse_to_data_modeling():
    source = (PLATFORM_DIR / "cli/main.py").read_text()
    block = source[source.index('if service_file == "6.0_data_modeling":'):]
    block = block[:block.index('if service_file == "8.0_data_analysis":')]
    assert "params['dwh_type']" in block


def _deployer(monkeypatch, outputs):
    import importlib.util
    import subprocess
    from types import SimpleNamespace

    spec = importlib.util.spec_from_file_location(
        "data_modeling_deployer", PLATFORM_DIR / "deployers/services/data_services/6.0_data_modeling.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cls = next(c for c in vars(module).values() if isinstance(c, type) and hasattr(c, "_wait_for_rollouts"))
    deployer = cls.__new__(cls)
    deployer.dry_run, deployer.kube_config = False, "kubeconfig"
    calls = []

    def run(cmd, **_):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout=outputs.pop(0) if len(outputs) > 1 else (outputs[0] if outputs else ""), stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    deployer.execute_command = calls.append
    deployer._add_or_keep_helm_repo = lambda *_: None
    return deployer, calls


def test_helm_does_not_wait_for_the_image_puller(monkeypatch):
    deployer, calls = _deployer(monkeypatch, [])
    deployer.deploy_service("jupyterhub", "https://example.invalid", "data-modeling-hub", "jupyterhub/jupyterhub",
                            "4.4.5", "data-modeling", __file__)
    helm = next(c for c in calls if c[:2] == ["helm", "upgrade"])
    assert "--wait" not in helm


def test_rollout_wait_covers_the_release_deployments_only(monkeypatch):
    rolling = "hub 2 1 1 1 1\nproxy 3 3 1 1 1\n"
    done = "hub 2 2 1 1 1\nproxy 3 3 1 1 1\n"
    deployer, calls = _deployer(monkeypatch, [rolling, done])
    deployer._wait_for_rollouts("data-modeling-hub", "data-modeling")
    assert len(calls) == 2
    assert calls[0][:3] == ["kubectl", "get", "deployments"]
    assert "app.kubernetes.io/instance=data-modeling-hub" in calls[0]


def test_rollout_wait_fails_when_the_hub_never_becomes_available(monkeypatch):
    import pytest

    deployer, _ = _deployer(monkeypatch, ["hub 2 2 1 1\n"])
    with pytest.raises(TimeoutError, match="hub 0/1"):
        deployer._wait_for_rollouts("data-modeling-hub", "data-modeling", timeout_seconds=0.05)


def test_rollout_timeout_reports_the_kubectl_error(monkeypatch):
    import subprocess
    from types import SimpleNamespace

    import pytest

    deployer, _ = _deployer(monkeypatch, [])
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: SimpleNamespace(
        returncode=1, stdout="", stderr="deployments.apps is forbidden"))
    with pytest.raises(TimeoutError, match="kubectl error: deployments.apps is forbidden"):
        deployer._wait_for_rollouts("data-modeling-hub", "data-modeling", timeout_seconds=0.05)

"""DataHub deployer: staged extras and the hand-over of the DataHub connection to Airflow."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

PLATFORM_DIR = Path(__file__).resolve().parents[1]


class _NoMetadata:
    def add_deployment_record(self, record):
        pass


@pytest.fixture()
def module(monkeypatch):
    monkeypatch.chdir(PLATFORM_DIR)
    spec = importlib.util.spec_from_file_location(
        "data_governance_deployer", PLATFORM_DIR / "deployers/services/data_services/7.0_data_governance.py"
    )
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def _bare(module, tmp_path):
    deployer = module.DataGovernanceDeployer.__new__(module.DataGovernanceDeployer)
    deployer.dry_run = False
    deployer.namespace = "data-governance"
    deployer.kube_config = str(tmp_path / "kubeconfig.yaml")
    return deployer


class _Cluster:
    def __init__(self, airflow=True, job_completes=True, key_after_sync=True, key_present=False):
        self.airflow = airflow
        self.job_completes = job_completes
        self.key_after_sync = key_after_sync
        self.key_present = key_present
        self.calls = []

    def run(self, command, **kwargs):
        verb = command[1]
        self.calls.append(command[1:4])
        ok = SimpleNamespace(returncode=0, stdout="", stderr="")
        failed = SimpleNamespace(returncode=1, stdout="", stderr="not found")
        if verb == "get" and command[2] == "externalsecret":
            return ok if self.airflow else failed
        if verb == "get" and command[2] == "secret":
            keys = "AIRFLOW_CONN_AWS\n" + ("AIRFLOW_CONN_DATAHUB_REST_DEFAULT\n" if self.key_present else "")
            return SimpleNamespace(returncode=0, stdout=keys, stderr="")
        if verb == "wait":
            return ok if self.job_completes else failed
        if verb == "annotate":
            self.key_present = self.key_after_sync
        return ok

    def verbs(self):
        return [call[0] for call in self.calls]


def _sync(module, monkeypatch, tmp_path, cluster):
    monkeypatch.setattr(module.subprocess, "run", cluster.run)
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    return _bare(module, tmp_path).sync_airflow_datahub_connection(sync_attempts=3)


def test_new_connection_is_synced_and_airflow_restarted_once(module, monkeypatch, tmp_path):
    cluster = _Cluster()
    assert _sync(module, monkeypatch, tmp_path, cluster) is True
    assert cluster.verbs() == ["get", "get", "wait", "annotate", "get", "rollout"]


def test_existing_connection_does_not_restart_airflow(module, monkeypatch, tmp_path):
    cluster = _Cluster(key_present=True)
    assert _sync(module, monkeypatch, tmp_path, cluster) is False
    assert "rollout" not in cluster.verbs() and "annotate" not in cluster.verbs()


def test_sync_is_skipped_without_airflow(module, monkeypatch, tmp_path):
    cluster = _Cluster(airflow=False)
    assert _sync(module, monkeypatch, tmp_path, cluster) is False
    assert cluster.verbs() == ["get"]


def test_unfinished_job_does_not_restart_airflow(module, monkeypatch, tmp_path):
    cluster = _Cluster(job_completes=False)
    assert _sync(module, monkeypatch, tmp_path, cluster) is False
    assert "rollout" not in cluster.verbs()


def test_missing_key_after_sync_does_not_restart_airflow(module, monkeypatch, tmp_path):
    cluster = _Cluster(key_after_sync=False)
    assert _sync(module, monkeypatch, tmp_path, cluster) is False
    assert "rollout" not in cluster.verbs()


def _manifests(post_deploy):
    from jinja2 import Environment, Undefined, select_autoescape

    class _Placeholder(Undefined):
        def __str__(self):
            return "placeholder"

        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            return _Placeholder()

    template = (PLATFORM_DIR / "charts/data_services_charts/data_governance/template_values.yaml").read_text()
    rendered = yaml.safe_load(
        Environment(autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False), undefined=_Placeholder).from_string(template).render(post_deploy=post_deploy, cloud_provider="gcp")
    )
    manifests = next(value for value in rendered.values() if isinstance(value, list))
    return {(item["kind"], item["metadata"]["name"]) for item in manifests}


def test_first_stage_extras_hold_nothing_that_needs_a_running_datahub():
    first = _manifests(post_deploy=False)
    assert not {kind for kind, _ in first} & {"Deployment", "Job", "Ingress", "Service"}
    assert ("ExternalSecret", "hashicorp-data-governance-datahub-sys-es-elastic-user-creds") in first


def test_final_stage_extras_add_the_mcp_server_and_jobs():
    final = _manifests(post_deploy=True)
    assert _manifests(post_deploy=False) < final
    assert {("Deployment", "data-governance-datahub-mcp"), ("Job", "data-governance-post-deploy"),
            ("Job", "data-governance-opensearch-replicas")} <= final

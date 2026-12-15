import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "services_monitoring", Path(__file__).resolve().parents[1] / "deployers/services/infra_services/7.0_services_monitoring.py")
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


def _deployer(tmp_path, cloud_provider):
    d = MOD.PlatformMonitoring.__new__(MOD.PlatformMonitoring)
    d.dashboards_dir = str(tmp_path)
    d.cloud_provider = cloud_provider
    d.namespace = "monitoring"
    return d


@pytest.fixture
def dashboards(tmp_path):
    (tmp_path / "folders.yaml").write_text(
        '00-main:\n  title: "00 Main"\nbq:\n  title: "04 Data Warehouse"\n  cloud_provider: gcp\n')
    (tmp_path / "00-main").mkdir()
    (tmp_path / "bq").mkdir()
    (tmp_path / "00-main" / "f2d-main.json").write_text(json.dumps({"uid": "f2d-main", "title": "Main"}))
    (tmp_path / "bq" / "f2d-bigquery.json").write_text(json.dumps({"uid": "f2d-bigquery", "title": "BQ"}))
    return tmp_path


def test_one_configmap_per_dashboard_with_folder_annotation(dashboards):
    manifests = _deployer(dashboards, "gcp").build_dashboard_configmaps()
    by_name = {m["metadata"]["name"]: m for m in manifests}
    assert set(by_name) == {"grafana-dashboard-f2d-main", "grafana-dashboard-f2d-bigquery"}
    main = by_name["grafana-dashboard-f2d-main"]
    assert main["metadata"]["labels"]["grafana_dashboard"] == "1"
    assert main["metadata"]["annotations"]["grafana_folder"] == "00 Main"
    assert "f2d-main.json" in main["data"]


def test_cloud_specific_folder_skipped_on_other_providers(dashboards):
    names = [m["metadata"]["name"] for m in _deployer(dashboards, "self-managed").build_dashboard_configmaps()]
    assert names == ["grafana-dashboard-f2d-main"]


def test_missing_folders_file_returns_nothing(tmp_path):
    assert _deployer(tmp_path, "gcp").build_dashboard_configmaps() == []


def test_repo_dashboards_are_valid_and_unique():
    root = Path(__file__).resolve().parents[1] / "charts/infra_services_charts/services_monitoring/dashboards"
    uids = []
    for path in root.glob("*/*.json"):
        data = json.loads(path.read_text())
        assert data["uid"] == path.stem
        uids.append(data["uid"])
    assert uids and len(uids) == len(set(uids))


def _features(tmp_path, **features):
    d = _deployer(tmp_path, features.pop("cloud_provider", "gcp"))
    d.platform_features = {"cloud_provider": d.cloud_provider, **features}
    return d


def test_dashboard_requirements_skip_unselected_services(tmp_path):
    (tmp_path / "folders.yaml").write_text('03-data:\n  title: "03 Data Services"\n')
    (tmp_path / "03-data").mkdir()
    for uid in ("f2d-data-streaming", "f2d-data-analysis", "f2d-airflow"):
        (tmp_path / "03-data" / f"{uid}.json").write_text(json.dumps({"uid": uid, "panels": []}))
    (tmp_path / "requirements.yaml").write_text(
        "f2d-data-streaming:\n  streaming: true\nf2d-data-analysis:\n  bi: superset\n")
    names = {m["metadata"]["name"] for m in
             _features(tmp_path, streaming=False, bi="lightdash", warehouse="snowflake").build_dashboard_configmaps()}
    assert names == {"grafana-dashboard-f2d-airflow"}
    names = {m["metadata"]["name"] for m in
             _features(tmp_path, streaming=True, bi="superset").build_dashboard_configmaps()}
    assert names == {"grafana-dashboard-f2d-airflow", "grafana-dashboard-f2d-data-streaming", "grafana-dashboard-f2d-data-analysis"}


def test_panels_with_unmet_requirement_are_removed(tmp_path):
    board = {"panels": [{"title": "Streaming", "fast2dev_requires": {"streaming": True}}, {"title": "Airflow"}]}
    out = _features(tmp_path, streaming=False).filter_dashboard(board)
    assert [p["title"] for p in out["panels"]] == ["Airflow"]
    assert "fast2dev_requires" not in json.dumps(out)


def test_alert_rules_filtered_and_deleted(tmp_path):
    import yaml
    rules = {"apiVersion": 1, "groups": [{"orgId": 1, "name": "data", "folder": "Platform Alerts", "interval": "1m", "rules": [
        {"uid": "stream", "labels": {"requires": "streaming=true"}},
        {"uid": "bi", "labels": {"requires": "bi=superset"}},
        {"uid": "always", "labels": {}}]}]}
    path = tmp_path / "alerts_cm.yaml"
    path.write_text(yaml.safe_dump({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "a"},
                                    "data": {"alerts.yaml": yaml.safe_dump(rules)}}))
    d = _features(tmp_path, streaming=False, bi="metabase")
    d.alert_values_path = str(path)
    d.filter_alert_rules()
    doc = yaml.safe_load(yaml.safe_load(path.read_text())["data"]["alerts.yaml"])
    assert [r["uid"] for r in doc["groups"][0]["rules"]] == ["always"]
    assert {r["uid"] for r in doc["deleteRules"]} == {"stream", "bi"}


def test_unknown_feature_keeps_everything(tmp_path):
    assert _features(tmp_path).feature_enabled({"streaming": True, "bi": "superset"})


def test_alert_rule_changes_roll_grafana(tmp_path):
    import yaml

    d = _deployer(tmp_path, "gcp")
    d.alert_values_path = str(tmp_path / "alerts_cm.yaml")
    (tmp_path / "alerts_cm.yaml").write_text("rules: a\n")
    first = d.alerts_checksum()
    (tmp_path / "alerts_cm.yaml").write_text("rules: b\n")
    assert d.alerts_checksum() != first and len(first) == 64

    # Rendered the way the deployer renders it.
    d.size, d.platform_environment = "small", "prod"
    template = Path(__file__).resolve().parents[1] / "charts/infra_services_charts/services_monitoring/template_values.yaml"
    out = tmp_path / "values.yaml"
    d.render_template(str(template), str(out), {"alerts_checksum": first})
    assert yaml.safe_load(out.read_text())["podAnnotations"] == {"checksum/alerts": first}

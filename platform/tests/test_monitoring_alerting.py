"""Grafana alerting: rule error handling, data source health rules and the e-mail template."""
import re
from pathlib import Path

import jinja2
import yaml

CHARTS = Path(__file__).resolve().parents[1] / "charts/infra_services_charts"


class _Placeholder(jinja2.Undefined):
    def __str__(self):
        return "placeholder"

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return _Placeholder()


def _render(path, **context):
    return yaml.safe_load(jinja2.Environment(undefined=_Placeholder).from_string(path.read_text()).render(**context))


def _rules():
    configmap = _render(CHARTS / "services_monitoring/template_alerts_cm.yaml")
    doc = yaml.safe_load(next(iter(configmap["data"].values())))
    return {rule["uid"]: rule for group in doc["groups"] for rule in group["rules"]}


def test_metric_rules_keep_their_state_when_a_data_source_fails():
    rules = _rules()
    health = {"f2d-metrics-source-unreachable", "f2d-logs-source-unreachable"}
    for uid, rule in rules.items():
        expected = "Alerting" if uid in health else "KeepLast"
        assert rule["execErrState"] == expected, uid


def test_each_data_source_has_one_reachability_rule():
    rules = _rules()
    by_source = {rules[uid]["data"][0]["datasourceUid"]: rules[uid]
                 for uid in ("f2d-metrics-source-unreachable", "f2d-logs-source-unreachable")}
    assert set(by_source) == {"prometheus", "loki"}
    for rule in by_source.values():
        assert rule["data"][0]["model"]["expr"] == "vector(1)"
        assert rule["data"][1]["model"]["conditions"][0]["evaluator"] == {"type": "lt", "params": [0]}
        assert rule["annotations"]["summary"] and rule["annotations"]["action"]


def test_short_prometheus_gap_does_not_page_about_the_pvc_autoscaler():
    rule = _rules()["f2d-pvc-autoscaler-blind"]
    assert rule["for"] == "20m"
    assert rule["data"][1]["model"]["conditions"][0]["evaluator"]["params"] == [20]


def _alerting():
    return _render(CHARTS / "services_monitoring/template_values.yaml", customer="acme",
                   alert_email="ops@example.com")["alerting"]


def test_email_contact_point_uses_the_platform_template():
    receiver = _alerting()["contactpoints.yaml"]["contactPoints"][0]["receivers"][0]
    assert receiver["settings"]["subject"] == '{{`{{ template "fast2dev.email.subject" . }}`}}'
    assert receiver["settings"]["message"] == '{{`{{ template "fast2dev.email.message" . }}`}}'


def test_email_template_is_a_helm_literal_with_the_customer_name():
    template = _alerting()["templates.yaml"]["templates"][0]["template"]
    literal = re.fullmatch(r"\{\{`(.*)`\}\}\s*", template, re.S)
    assert literal, "Helm tpl would evaluate the notification template"
    body = literal.group(1)
    for name in ("fast2dev.email.subject", "fast2dev.email.message", "fast2dev.email.alert"):
        assert f'define "{name}"' in body
    assert "[acme]" in body and "firing on acme" in body
    assert "What to do" in body and "Dashboard:" in body


def test_prometheus_server_is_not_moved_by_node_scale_down():
    values = _render(CHARTS / "services_metrics/template_values.yaml")
    assert values["server"]["podAnnotations"]["cluster-autoscaler.kubernetes.io/safe-to-evict"] == "false"

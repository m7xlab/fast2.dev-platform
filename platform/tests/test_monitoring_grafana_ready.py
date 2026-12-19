"""Monitoring deployer: the control-plane token step waits until the Grafana API answers."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import requests

PLATFORM_DIR = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "services_monitoring_deployer", PLATFORM_DIR / "deployers/services/infra_services/7.0_services_monitoring.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
Monitoring = next(v for v in vars(module).values() if isinstance(v, type) and hasattr(v, "ensure_control_plane_grafana_token"))


def test_health_is_ready_only_on_http_200(monkeypatch):
    replies = iter([503, 200])
    monkeypatch.setattr(module.requests, "get", lambda *a, **k: SimpleNamespace(status_code=next(replies)))
    assert Monitoring._grafana_health("https://grafana") == (False, "HTTP 503")
    assert Monitoring._grafana_health("https://grafana") == (True, "HTTP 200")


def test_health_connection_error_keeps_waiting(monkeypatch):
    def refuse(*a, **k):
        raise requests.ConnectionError("refused")
    monkeypatch.setattr(module.requests, "get", refuse)
    assert Monitoring._grafana_health("https://grafana") == (False, "ConnectionError")


def test_token_step_waits_for_grafana_before_checking_the_token(monkeypatch):
    import base64
    import json
    order = []
    admin = {"data": {"adminUser": base64.b64encode(b"admin").decode(), "adminPassword": base64.b64encode(b"pw").decode()}}
    token = base64.b64encode(b"existing-token").decode()

    def kubectl(args):
        order.append("kubectl " + args[2])
        if args[2] == "root-secrets-monitoring":
            return SimpleNamespace(returncode=0, stdout=json.dumps(admin))
        return SimpleNamespace(returncode=0, stdout=token)

    monkeypatch.setattr(module, "wait_until", lambda check, timeout, what, log: order.append(what))
    monkeypatch.setattr(module.requests, "get", lambda url, **k: order.append(url) or SimpleNamespace(status_code=200))
    fake = SimpleNamespace(dry_run=False, namespace="monitoring", ingress_host="grafana.example.com",
                           GRAFANA_READY_TIMEOUT_S=1, CONTROL_PLANE_GRAFANA_SECRET="cp-grafana",
                           CONTROL_PLANE_NAMESPACE="data-control-plane",
                           _grafana_health=Monitoring._grafana_health, _kubectl_quiet=kubectl)
    Monitoring.ensure_control_plane_grafana_token(fake)
    assert order == [
        "kubectl root-secrets-monitoring",
        "Grafana API",
        "kubectl cp-grafana",
        "https://grafana.example.com/api/user",
    ]


def test_grafana_that_never_answers_raises_gate_error_after_the_timeout(monkeypatch):
    import pytest
    from utils import readiness

    monkeypatch.delenv("FAST2DEV_GENERATE_ONLY", raising=False)
    monkeypatch.setattr(readiness, "generate_only", lambda: False)
    monkeypatch.setattr(readiness.time, "sleep", lambda s: None)
    clock = iter(range(0, 100000, 100))
    monkeypatch.setattr(readiness.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(module.requests, "get", lambda *a, **k: SimpleNamespace(status_code=503))
    with pytest.raises(readiness.GateError, match="Grafana API not ready after 600s: HTTP 503"):
        readiness.wait_until(lambda: Monitoring._grafana_health("https://grafana"),
                             Monitoring.GRAFANA_READY_TIMEOUT_S, "Grafana API", lambda m: None)

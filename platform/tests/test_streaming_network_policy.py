import subprocess
from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parents[1] / "charts/data_services_charts/data_streaming/seatunnel"


def _render() -> list[dict]:
    out = subprocess.run(["helm", "template", "s", str(CHART)], capture_output=True, text=True, check=True).stdout
    return [doc for doc in yaml.safe_load_all(out) if doc]


def _deployments(docs: list[dict]) -> dict[str, dict]:
    """Deployments keyed by their app.kubernetes.io/component label (master, worker)."""
    return {
        d["spec"]["template"]["metadata"]["labels"]["app.kubernetes.io/component"]: d
        for d in docs
        if d["kind"] == "Deployment"
    }


def _port_names(deployment: dict) -> set[str]:
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    return {p["name"] for p in container.get("ports", [])}


def test_every_port_the_network_policy_opens_is_declared_on_master_and_worker():
    docs = _render()
    policy = next(d for d in docs if d["kind"] == "NetworkPolicy")
    allowed = {p["port"] for rule in policy["spec"]["ingress"] for p in rule.get("ports", []) if isinstance(p["port"], str)}
    deployments = _deployments(docs)
    assert {"master", "worker"} <= set(deployments)
    for name in ("master", "worker"):
        assert allowed <= _port_names(deployments[name]), name


def test_worker_metrics_port_matches_its_scrape_annotation():
    worker = _deployments(_render())["worker"]
    annotations = worker["spec"]["template"]["metadata"].get("annotations", {})
    container = worker["spec"]["template"]["spec"]["containers"][0]
    rest = next(p for p in container["ports"] if p["name"] == "rest")
    assert annotations["prometheus.io/scrape"] == "true"
    assert str(rest["containerPort"]) == annotations["prometheus.io/port"]

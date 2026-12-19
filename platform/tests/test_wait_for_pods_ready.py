"""wait_for_pods_ready: pods evicted before the upgrade, or already replaced, must not block the wait.

An evicted pod with no replacement yet, and any other failed pod, still blocks it.
"""
import json
import subprocess
from types import SimpleNamespace

import pytest

from utils import helm_utils

OLD = "2020-01-01T00:00:00Z"
DURING = "2999-01-01T00:00:00Z"
LATER = "2999-01-02T00:00:00Z"


def pod(name, owner, phase="Running", ready=True, reason=None, created=OLD, ready_changed=None, disrupted=None,
        finished=None):
    conditions = [{"type": "Ready", "status": "True" if ready else "False", "lastTransitionTime": ready_changed or created}]
    if disrupted:
        conditions.append({"type": "DisruptionTarget", "status": "True", "lastTransitionTime": disrupted})
    status = {"phase": phase, "conditions": conditions}
    if finished:
        status["containerStatuses"] = [{"state": {"terminated": {"finishedAt": finished}}}]
    if reason:
        status["reason"] = reason
    return {"metadata": {"name": name, "creationTimestamp": created, "ownerReferences": [{"uid": owner}]},
            "status": status}


def evicted(name, owner, **kwargs):
    return pod(name, owner, phase="Failed", ready=False, reason="Evicted", **kwargs)


def _kubectl(*polls):
    calls = iter(polls)

    def run(*args, **kwargs):
        return SimpleNamespace(returncode=0, stdout=json.dumps({"items": next(calls)}), stderr="")

    return run


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.delenv(helm_utils.GENERATE_ONLY_ENV, raising=False)
    monkeypatch.setattr(helm_utils.time, "sleep", lambda s: None)


def _times_out(monkeypatch, pods, match):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout=json.dumps({"items": pods}), stderr=""))
    clock = iter(range(0, 100000, 100))
    monkeypatch.setattr(helm_utils.time, "monotonic", lambda: next(clock))
    with pytest.raises(TimeoutError, match=match):
        helm_utils.wait_for_pods_ready("app=x", "ns", "/kubeconfig")


def test_pod_evicted_before_the_upgrade_is_ignored(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _kubectl([pod("gms-new", "rs-2"), evicted("gms-old", "rs-1", disrupted=OLD)]))
    helm_utils.wait_for_pods_ready("app=x", "ns", "/kubeconfig")


def test_pod_evicted_during_the_wait_is_ignored_once_its_replacement_is_ready(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _kubectl(
        [evicted("worker-0", "sts", disrupted=DURING)],
        [evicted("worker-0", "sts", disrupted=DURING), pod("worker-1", "sts", phase="Pending", ready=False, created=LATER)],
        [evicted("worker-0", "sts", disrupted=DURING), pod("worker-1", "sts", created=LATER)],
    ))
    helm_utils.wait_for_pods_ready("app=x", "ns", "/kubeconfig")


def test_new_pod_evicted_during_rollout_blocks_until_replaced(monkeypatch):
    _times_out(monkeypatch, [pod("web-old", "rs-1"), evicted("web-new", "rs-2", disrupted=DURING)],
               "web-new=Failed/not-ready")


def test_sibling_replica_created_before_the_eviction_is_not_a_replacement(monkeypatch):
    _times_out(monkeypatch, [pod("web-a", "rs-2"), evicted("web-b", "rs-2", disrupted=DURING)],
               "web-b=Failed/not-ready")


def test_pod_not_ready_before_eviction_uses_the_disruption_time(monkeypatch):
    stuck = evicted("web-new", "rs-2", ready_changed=OLD, disrupted=DURING)
    _times_out(monkeypatch, [pod("web-old", "rs-1"), stuck], "web-new=Failed/not-ready")


def test_container_end_time_is_used_without_a_disruption_condition(monkeypatch):
    stuck = evicted("web-new", "rs-2", ready_changed=OLD, finished=DURING)
    _times_out(monkeypatch, [pod("web-old", "rs-1"), stuck], "web-new=Failed/not-ready")


def test_unparseable_timestamp_counts_as_not_stale(monkeypatch):
    broken = evicted("web-new", "rs-2", ready_changed="not-a-time", created="not-a-time")
    _times_out(monkeypatch, [pod("web-old", "rs-1"), broken], "web-new=Failed/not-ready")


def test_failed_new_pod_blocks_the_wait_during_a_rollout(monkeypatch):
    _times_out(monkeypatch, [pod("web-old", "rs-1"), pod("web-new", "rs-2", phase="Failed", ready=False, reason="Error")],
               "web-new=Failed/not-ready")


def test_not_ready_pod_still_times_out(monkeypatch):
    _times_out(monkeypatch, [pod("worker", "sts", ready=False)], "worker=Running/not-ready")


def test_pod_evicted_just_before_the_wait_is_not_treated_as_stale(monkeypatch):
    from datetime import datetime, timedelta, timezone

    just_now = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
    _times_out(monkeypatch, [pod("web-old", "rs-1"), evicted("web-new", "rs-2", disrupted=just_now)],
               "web-new=Failed/not-ready")


def test_without_an_eviction_time_a_newer_pod_is_still_a_replacement(monkeypatch):
    evicted_pod = evicted("web-0", "rs-2", created=DURING)
    evicted_pod["status"]["conditions"] = []
    monkeypatch.setattr(subprocess, "run", _kubectl([evicted_pod, pod("web-1", "rs-2", created=LATER)]))
    helm_utils.wait_for_pods_ready("app=x", "ns", "/kubeconfig")

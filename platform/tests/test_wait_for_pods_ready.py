"""wait_for_pods_ready: pods evicted before the upgrade, or already replaced, must not block the wait.

An evicted pod with no replacement yet, and any other failed pod, still blocks it.
"""
import json
import subprocess
from types import SimpleNamespace

import pytest

from utils import helm_utils

BEFORE = "2020-01-01T00:00:00Z"
AFTER = "2999-01-01T00:00:00Z"


def pod(name, owner, phase="Running", ready=True, reason=None, changed=BEFORE):
    status = {"phase": phase, "conditions": [
        {"type": "Ready", "status": "True" if ready else "False", "lastTransitionTime": changed}]}
    if reason:
        status["reason"] = reason
    return {"metadata": {"name": name, "ownerReferences": [{"uid": owner}]}, "status": status}


def evicted(name, owner, changed=BEFORE):
    return pod(name, owner, phase="Failed", ready=False, reason="Evicted", changed=changed)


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
    monkeypatch.setattr(subprocess, "run", _kubectl([pod("gms-new", "rs-2"), evicted("gms-old", "rs-1")]))
    helm_utils.wait_for_pods_ready("app=x", "ns", "/kubeconfig")


def test_evicted_pod_waits_for_its_replacement(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _kubectl(
        [evicted("worker-0", "sts")],
        [evicted("worker-0", "sts"), pod("worker-1", "sts", phase="Pending", ready=False)],
        [evicted("worker-0", "sts"), pod("worker-1", "sts")],
    ))
    helm_utils.wait_for_pods_ready("app=x", "ns", "/kubeconfig")


def test_new_pod_evicted_during_rollout_blocks_until_replaced(monkeypatch):
    _times_out(monkeypatch, [pod("web-old", "rs-1"), evicted("web-new", "rs-2", changed=AFTER)],
               "web-new=Failed/not-ready")


def test_failed_new_pod_blocks_the_wait_during_a_rollout(monkeypatch):
    _times_out(monkeypatch, [pod("web-old", "rs-1"), pod("web-new", "rs-2", phase="Failed", ready=False, reason="Error")],
               "web-new=Failed/not-ready")


def test_not_ready_pod_still_times_out(monkeypatch):
    _times_out(monkeypatch, [pod("worker", "sts", ready=False)], "worker=Running/not-ready")

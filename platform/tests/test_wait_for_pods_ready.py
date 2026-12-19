"""wait_for_pods_ready: evicted pods left behind must not block the wait; other failed pods must."""
import subprocess
from types import SimpleNamespace

import pytest

from utils import helm_utils


def _kubectl(*outputs):
    calls = iter(outputs)

    def run(*args, **kwargs):
        return SimpleNamespace(returncode=0, stdout=next(calls), stderr="")

    return run


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.delenv(helm_utils.GENERATE_ONLY_ENV, raising=False)
    monkeypatch.setattr(helm_utils.time, "sleep", lambda s: None)


def test_evicted_pod_is_ignored_when_the_others_are_ready(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _kubectl("worker-new=True Running \nworker-old=False Failed Evicted\n"))
    helm_utils.wait_for_pods_ready("app=x", "ns", "/kubeconfig")


def test_only_evicted_pods_keep_waiting_for_the_replacement(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _kubectl(
        "worker-old=False Failed Evicted\n",
        "worker-old=False Failed Evicted\nworker-new=False Pending \n",
        "worker-old=False Failed Evicted\nworker-new=True Running \n",
    ))
    helm_utils.wait_for_pods_ready("app=x", "ns", "/kubeconfig")


def test_not_ready_pod_still_times_out(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="worker=False Running \n", stderr=""))
    clock = iter(range(0, 100000, 100))
    monkeypatch.setattr(helm_utils.time, "monotonic", lambda: next(clock))
    with pytest.raises(TimeoutError, match="worker=Running/not-ready"):
        helm_utils.wait_for_pods_ready("app=x", "ns", "/kubeconfig")


def test_failed_new_pod_blocks_the_wait_during_a_rollout(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout="worker-old=True Running \nworker-new=False Failed Error\n", stderr=""))
    clock = iter(range(0, 100000, 100))
    monkeypatch.setattr(helm_utils.time, "monotonic", lambda: next(clock))
    with pytest.raises(TimeoutError, match="worker-new=Failed/not-ready"):
        helm_utils.wait_for_pods_ready("app=x", "ns", "/kubeconfig")

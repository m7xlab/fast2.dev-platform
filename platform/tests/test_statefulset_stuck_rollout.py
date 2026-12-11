"""An upgrade replaces a StatefulSet pod that never became Ready on the previous revision."""
from types import SimpleNamespace

from utils import readiness

STS = {"items": [{"metadata": {"name": "cp"}, "spec": {"selector": {"matchLabels": {"app": "cp"}}},
                  "status": {"currentRevision": "old", "updateRevision": "new"}}]}


def _pod(name, rev, ready):
    return {"metadata": {"name": name, "labels": {"controller-revision-hash": rev}},
            "status": {"conditions": [{"type": "Ready", "status": "True" if ready else "False"}]}}


def _fake(monkeypatch, sts, pods):
    deleted = []

    def fake_items(args, kc):
        return sts["items"] if args[1] == "statefulset" else pods

    def fake_kubectl(args, kc, **kw):
        if args[0] == "delete":
            deleted.append(args[2])
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(readiness, "items", fake_items)
    monkeypatch.setattr(readiness, "kubectl", fake_kubectl)
    return deleted


def test_crashlooping_pod_on_old_revision_is_replaced(monkeypatch):
    deleted = _fake(monkeypatch, STS, [_pod("cp-0", "old", ready=False)])
    assert readiness.replace_unready_old_revision_pods("ns", "kc", log=lambda m: None) == ["cp-0"]
    assert deleted == ["cp-0"]


def test_ready_pods_and_new_revision_pods_are_left_alone(monkeypatch):
    deleted = _fake(monkeypatch, STS, [_pod("cp-0", "old", ready=True), _pod("cp-1", "new", ready=False)])
    assert readiness.replace_unready_old_revision_pods("ns", "kc", log=lambda m: None) == []
    assert deleted == []


def test_nothing_happens_when_no_rollout_is_pending(monkeypatch):
    sts = {"items": [{**STS["items"][0], "status": {"currentRevision": "same", "updateRevision": "same"}}]}
    deleted = _fake(monkeypatch, sts, [_pod("cp-0", "same", ready=False)])
    assert readiness.replace_unready_old_revision_pods("ns", "kc", log=lambda m: None) == []
    assert deleted == []

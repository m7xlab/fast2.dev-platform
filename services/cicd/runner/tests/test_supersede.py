import pytest

from fast2dev_ci.supersede import older_runs
from fast2dev_ci.util import CIError


def wf(name, created, phase="Running", shutdown=None):
    spec = {"shutdown": shutdown} if shutdown else {}
    return {"metadata": {"name": name, "creationTimestamp": created}, "status": {"phase": phase}, "spec": spec}


def test_only_older_active_runs_are_selected():
    items = [
        wf("me", "2026-11-20T10:05:00Z"),
        wf("old-running", "2026-11-20T10:00:00Z"),
        wf("old-queued", "2026-11-20T10:01:00Z", phase="Pending"),
        wf("old-done", "2026-11-20T09:00:00Z", phase="Succeeded"),
        wf("old-stopping", "2026-11-20T10:02:00Z", shutdown="Stop"),
        wf("newer", "2026-11-20T10:06:00Z"),
    ]
    assert older_runs(items, "me") == ["old-queued", "old-running"]


def test_self_missing_fails():
    with pytest.raises(CIError):
        older_runs([wf("other", "2026-11-20T10:00:00Z")], "me")

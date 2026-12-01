"""Destroy removes SGClusters before the StackGres operator, then clears leftover finalizers."""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

from cli import destroy as destroy_mod


def test_sgcluster_deleted_before_operator_and_finalizer_cleared(monkeypatch):
    d = destroy_mod.EnvironmentDestroyer.__new__(destroy_mod.EnvironmentDestroyer)
    d.state = SimpleNamespace(is_service_deployed=lambda _k, s: s == "5.0_stackgres_postgresql")
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        out = "global-postgresql pg\n" if cmd[:3] == ["kubectl", "get", "sgclusters.stackgres.io"] else ""
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    monkeypatch.setattr(destroy_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(d, "_destroy_helm_release", lambda s: calls.append(["helm-uninstall", s]))
    d._destroy_infrastructure_services()

    verbs = [c[1] if c[0] == "kubectl" else c[0] for c in calls]
    assert verbs == ["get", "delete", "helm-uninstall", "get", "patch"]
    assert calls[1][3:6] == ["pg", "-n", "global-postgresql"]

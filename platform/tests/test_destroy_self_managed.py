"""Destroy on a self-managed cluster removes fast2.dev but keeps the user's cluster, kubeconfig and workloads."""
from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

from cli import destroy as destroy_mod


def _destroyer(tmp_path, cloud="self-managed"):
    kc = tmp_path / "user-kubeconfig"
    kc.write_text("apiVersion: v1\n")
    state_file = tmp_path / "deployment_state.json"
    state_file.write_text("{}")
    d = destroy_mod.EnvironmentDestroyer.__new__(destroy_mod.EnvironmentDestroyer)
    d.state_file = str(state_file)
    d.cloud_errors = []
    d.state = SimpleNamespace(
        kubeconfig_path=str(kc),
        config={"cloud_provider": cloud, "onprem_kubeconfig_path": str(kc)},
        deployed_services={"infrastructure_services": {}, "data_services": {}},
    )
    return d, kc


def _record_kubectl(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(destroy_mod.subprocess, "run", fake_run)
    return calls


def test_keeps_user_kubeconfig(tmp_path, monkeypatch):
    d, kc = _destroyer(tmp_path)
    monkeypatch.setattr(d, "_cleanup_temp_files", lambda: None)
    d._cleanup_state()
    assert kc.exists()
    assert not Path(d.state_file).exists()


def test_owned_cluster_kubeconfig_is_removed(tmp_path, monkeypatch):
    d, kc = _destroyer(tmp_path, cloud="gcp")
    monkeypatch.setattr(d, "_cleanup_temp_files", lambda: None)
    d._cleanup_state()
    assert not kc.exists()


def test_user_pdbs_are_left_alone(tmp_path, monkeypatch):
    d, _ = _destroyer(tmp_path)
    calls = _record_kubectl(monkeypatch)
    d._delete_pod_disruption_budgets()
    assert calls == []


def test_no_cloud_teardown_and_no_error(tmp_path, monkeypatch, capsys):
    d, _ = _destroyer(tmp_path)
    calls = _record_kubectl(monkeypatch)
    d._destroy_cloud_infrastructure()
    out = capsys.readouterr().out
    assert calls == []
    assert "Unsupported" not in out
    assert "keeps running" in out


def test_kubeconfig_falls_back_to_onprem_path(tmp_path):
    d, kc = _destroyer(tmp_path)
    d.state.kubeconfig_path = str(tmp_path / "missing")
    assert d._ensure_kubeconfig() == str(kc)


def test_removes_platform_cluster_scoped_objects(tmp_path, monkeypatch):
    d, _ = _destroyer(tmp_path)
    steps = []
    for name in ("_destroy_data_services", "_destroy_infrastructure_services", "_delete_crds"):
        monkeypatch.setattr(d, name, lambda n=name: steps.append(n))
    monkeypatch.setattr(d, "_present_custom_namespaces", lambda: ["vault"])
    monkeypatch.setattr(d, "_wait_namespaces_gone", lambda ns, t: True)
    monkeypatch.setattr(d, "_delete_webhooks_for", lambda ns: steps.append("webhooks"))
    monkeypatch.setattr(d, "_delete_released_volumes", lambda ns: steps.append("volumes"))
    calls = _record_kubectl(monkeypatch)
    monkeypatch.setenv("KUBECONFIG", "")
    d._destroy_kubernetes_resources()
    assert steps == ["_destroy_data_services", "_destroy_infrastructure_services",
                     "webhooks", "_delete_crds", "volumes"]
    assert ["kubectl", "delete", "namespace", "vault", "--wait=false"] in calls
    assert not any("pdb" in c for c in calls)
    assert d.cloud_errors == []


def test_stuck_namespaces_are_reported(tmp_path, monkeypatch):
    d, _ = _destroyer(tmp_path)
    for name in ("_destroy_data_services", "_destroy_infrastructure_services"):
        monkeypatch.setattr(d, name, lambda: None)
    monkeypatch.setattr(d, "_present_custom_namespaces", lambda: ["vault"])
    monkeypatch.setattr(d, "_wait_namespaces_gone", lambda ns, t: False)
    _record_kubectl(monkeypatch)
    d._destroy_kubernetes_resources()
    assert d.cloud_errors == ["platform namespaces are still terminating"]


def test_state_is_kept_when_destroy_is_incomplete(tmp_path, monkeypatch):
    d, kc = _destroyer(tmp_path, cloud="gcp")
    monkeypatch.setattr(d, "_cleanup_temp_files", lambda: None)
    d.cloud_errors.append("GCP terragrunt destroy timed out")
    d._cleanup_state()
    assert Path(d.state_file).exists()
    assert kc.exists()

"""After phase 6 the Terragrunt files are gone; check/reset/destroy fetch the kubeconfig with gcloud."""
from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

from cli import destroy as destroy_mod


def _destroyer(tmp_path, monkeypatch, cloud="gcp", project="fast2dev-acme"):
    monkeypatch.chdir(tmp_path)
    d = destroy_mod.EnvironmentDestroyer.__new__(destroy_mod.EnvironmentDestroyer)
    kc = "terraform/google_cloud/terragrunt/bi-platform/17-kubeconfig/kubeconfig"
    d.state = SimpleNamespace(kubeconfig_path=kc, config={"cloud_provider": cloud, "gcp_project_id": project})
    return d, kc


def test_fetches_with_gcloud_when_root_hcl_is_gone(tmp_path, monkeypatch):
    d, kc = _destroyer(tmp_path, monkeypatch)
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if cmd[:4] == ["gcloud", "container", "clusters", "list"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="europe-central2-c\n", stderr="")
        Path(kw["env"]["KUBECONFIG"]).write_text("apiVersion: v1\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(destroy_mod.shutil, "which", lambda _: "/usr/bin/gcloud")
    monkeypatch.setattr(destroy_mod.subprocess, "run", fake_run)
    assert d._ensure_kubeconfig() == kc
    assert Path(kc).is_file()
    assert calls[1][:5] == ["gcloud", "container", "clusters", "get-credentials", destroy_mod.GKE_CLUSTER_NAME]
    assert calls[1][5:] == ["--location", "europe-central2-c", "--project", "fast2dev-acme"]


def test_no_cluster_found_returns_none(tmp_path, monkeypatch):
    d, _ = _destroyer(tmp_path, monkeypatch)
    monkeypatch.setattr(destroy_mod.shutil, "which", lambda _: "/usr/bin/gcloud")
    monkeypatch.setattr(destroy_mod.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""))
    assert d._ensure_kubeconfig() is None


def test_non_gcp_is_untouched(tmp_path, monkeypatch):
    d, _ = _destroyer(tmp_path, monkeypatch, cloud="aws")
    monkeypatch.setattr(destroy_mod.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no calls")))
    assert d._ensure_kubeconfig() is None

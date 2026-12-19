"""GKE node boot disk size: default, CLI value and rendered root.hcl."""
import importlib
import os
import re
from pathlib import Path

import pytest

PLATFORM_DIR = Path(__file__).resolve().parents[1]
google_cloud = importlib.import_module("deployers.clouds.google_cloud")


def _manager(**kwargs):
    return google_cloud.GoogleCloudManager(
        deployment="advanced", billing_account_id="000000-000000-000000", parent_folder="folders/1",
        customer="acme", domain_name="example.com", admin_email="admin@example.com",
        whitelisted_ips="", region="europe-north1", project_id="acme-project",
        gke_machine_type="e2-standard-4", gke_spot="false", dry_run=True, **kwargs,
    )


def _rendered_disk_size(manager, tmp_path, monkeypatch):
    monkeypatch.chdir(PLATFORM_DIR)
    manager.terragrunt_hcl_path = str(tmp_path / "root.hcl")
    manager.render_terragrunt_hcl()
    return re.search(r"gke_disk_size = (\S+)", (tmp_path / "root.hcl").read_text()).group(1)


def test_default_disk_size_is_100_gb(tmp_path, monkeypatch):
    manager = _manager()
    assert manager.gke_disk_size == 100
    assert _rendered_disk_size(manager, tmp_path, monkeypatch) == "100"


class _Args:
    """CLI namespace: listed values, everything else unset."""

    def __init__(self, **values):
        self.__dict__.update(values)

    def __getattr__(self, name):
        return None


def test_disk_size_from_cli_reaches_root_hcl(tmp_path, monkeypatch):
    args = _Args(deployment="advanced", customer="acme", domain_name="example.com", region="europe-north1",
                 project_id="acme-project", whitelisted_ips="", gke_machine_type="e2-standard-4",
                 gke_spot="false", dry_run=True, gke_disk_size=200)
    manager = google_cloud.GoogleCloudManager.from_cli_args(args)
    assert manager.gke_disk_size == 200
    assert _rendered_disk_size(manager, tmp_path, monkeypatch) == "200"


@pytest.mark.parametrize("size", [0, -5, 9])
def test_disk_size_below_gcp_minimum_is_rejected(size):
    with pytest.raises(ValueError, match="at least 10 GB"):
        _manager(gke_disk_size=size)


def test_basic_template_uses_100_gb():
    text = (PLATFORM_DIR / "terraform/google_cloud/templates/root.hcl_basic_template").read_text()
    assert "gke_disk_size = 100" in text

"""Proxmox VE (Talos) Phase-1 target: settings, network checks, rendering and the wizard."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from cli import proxmox_wizard
from cli.config import load_config_from_file
from deployers.clouds import proxmox_cloud as pc
from utils.proxmox_api import Storage

PLATFORM = Path(__file__).resolve().parents[1]

STATE = {
    "customer": "acme",
    "proxmox_api_url": "https://pve.example.com:8006/",
    "proxmox_token_id": "fast2dev@pve!terraform",
    "proxmox_insecure": True,
    "proxmox_hosts": ["pve1", "pve2"],
    "proxmox_control_planes": 1,
    "proxmox_workers": 3,
    "proxmox_image_storage": "local",
    "proxmox_image_storage_shared": False,
    "proxmox_vm_storage": "local-lvm",
    "proxmox_csi_storage": "",
    "proxmox_bridge": "vmbr0",
    "proxmox_vlan_id": None,
    "proxmox_network_cidr": "192.168.10.0/24",
    "proxmox_gateway": "192.168.10.1",
    "proxmox_dns_servers": ["1.1.1.1"],
    "proxmox_vip": "192.168.10.10",
    "proxmox_node_ips": ["192.168.10.11", "192.168.10.21", "192.168.10.22", "192.168.10.23"],
    "proxmox_lb_pool": "192.168.10.50-192.168.10.54",
    "proxmox_vmid_start": 900,
}


# ---------------------------------------------------------------- network


def test_valid_network_has_no_problems():
    assert pc.validate_network("192.168.10.0/24", "192.168.10.1", "192.168.10.10",
                               ["192.168.10.11"], "192.168.10.50-192.168.10.54") == []


@pytest.mark.parametrize("vip, nodes, pool, expected", [
    ("192.168.11.10", ["192.168.10.11"], "192.168.10.50-192.168.10.54", "outside"),
    ("192.168.10.10", ["192.168.10.10"], "192.168.10.50-192.168.10.54", "already used"),
    ("192.168.10.10", ["192.168.10.1"], "192.168.10.50-192.168.10.54", "already used by the gateway"),
    ("192.168.10.10", ["192.168.10.52"], "192.168.10.50-192.168.10.54", "contains 192.168.10.52"),
    ("192.168.10.10", ["192.168.10.11"], "192.168.10.54-192.168.10.50", "ends before it starts"),
    ("192.168.10.10", ["192.168.10.11"], "192.168.10.50", "<first>-<last>"),
    ("192.168.10.255", ["192.168.10.11"], "192.168.10.50-192.168.10.54", "broadcast"),
])
def test_network_problems(vip, nodes, pool, expected):
    problems = pc.validate_network("192.168.10.0/24", "192.168.10.1", vip, nodes, pool)
    assert any(expected in p for p in problems), problems


# ---------------------------------------------------------------- nodes


def test_nodes_are_named_spread_and_sized():
    nodes = pc.build_nodes("acme", ["pve1", "pve2"], STATE["proxmox_node_ips"], 1, 3, 900)
    assert list(nodes) == ["acme-cp01", "acme-w01", "acme-w02", "acme-w03"]
    assert [n["host"] for n in nodes.values()] == ["pve1", "pve2", "pve1", "pve2"]
    assert [n["vm_id"] for n in nodes.values()] == [900, 901, 902, 903]
    assert nodes["acme-cp01"]["role"] == "controlplane"
    assert nodes["acme-w01"]["memory_mib"] == pc.NODE_SIZES["worker"]["memory_gb"] * 1024


@pytest.mark.parametrize("cps, workers, ips, msg", [
    (2, 3, 5, "1 or 3"),
    (1, 0, 1, "At least one worker"),
    (1, 3, 3, "4 node IPs are needed"),
])
def test_node_plan_errors(cps, workers, ips, msg):
    with pytest.raises(pc.ProxmoxConfigError, match=msg):
        pc.build_nodes("acme", ["pve1"], [f"10.0.0.{i}" for i in range(ips)], cps, workers, 900)


# ---------------------------------------------------------------- cluster config


def test_cluster_config_from_state():
    c = pc.build_cluster_config(dict(STATE))
    assert c["cluster_name"] == "fast2dev-acme"
    assert c["proxmox_api_url"] == "https://pve.example.com:8006/api2/json"
    assert c["csi_storage"] == "local-lvm"
    assert c["network_prefix"] == 24
    assert (c["lb_pool_start"], c["lb_pool_stop"]) == ("192.168.10.50", "192.168.10.54")
    assert c["vlan_id"] is None
    assert c["talos_version"] == pc.TALOS_VERSION
    assert "token_secret" not in yaml.safe_dump(c)


def test_cluster_config_reports_missing_and_bad_settings():
    with pytest.raises(pc.ProxmoxConfigError, match="proxmox_vip"):
        pc.build_cluster_config({**STATE, "proxmox_vip": ""})
    with pytest.raises(pc.ProxmoxConfigError, match="contains"):
        pc.build_cluster_config({**STATE, "proxmox_lb_pool": "192.168.10.10-192.168.10.20"})
    with pytest.raises(pc.ProxmoxConfigError, match="https://"):
        pc.build_cluster_config({**STATE, "proxmox_api_url": "http://pve:8006"})


def test_terragrunt_env_carries_token_only_in_environment():
    env = pc.terragrunt_env("https://pve:8006/api2/json", "u@pve!t", "s3cret", True)
    assert env["PROXMOX_VE_ENDPOINT"] == "https://pve:8006"
    assert env["PROXMOX_VE_API_TOKEN"] == "u@pve!t=s3cret"
    assert env["TF_VAR_proxmox_token_secret"] == "s3cret"
    with pytest.raises(pc.ProxmoxConfigError):
        pc.terragrunt_env("https://pve:8006", "u@pve!t", "", True)


def test_render_writes_defaults_and_root_without_secret(tmp_path, monkeypatch):
    shutil.copytree(PLATFORM / "terraform" / "proxmox_cloud", tmp_path / "terraform" / "proxmox_cloud")
    monkeypatch.chdir(tmp_path)
    pc.ProxmoxCloudManager(dict(STATE), "s3cret", dry_run=True).apply()
    defaults = (tmp_path / pc.TERRAGRUNT_DIR / "defaults.yaml").read_text()
    assert "s3cret" not in defaults
    assert yaml.safe_load(defaults)["nodes"]["acme-cp01"]["ip"] == "192.168.10.11"
    assert (tmp_path / pc.BI_PLATFORM_DIR / "root.hcl").is_file()


def test_units_read_every_key_they_use():
    """Every local.cfg.<key> in the units exists in build_cluster_config's output."""
    import re
    keys = set(pc.build_cluster_config(dict(STATE)))
    for hcl in (PLATFORM / "terraform" / "proxmox_cloud" / "terragrunt" / "bi-platform").glob("*/terragrunt.hcl"):
        used = set(re.findall(r"local\.cfg\.(\w+)", hcl.read_text()))
        assert used <= keys, (hcl.parent.name, used - keys)


# ---------------------------------------------------------------- config file


def test_onprem_example_selects_onprem_block():
    cfg = load_config_from_file(str(PLATFORM / "cli" / "deployment_configuration_onprem_example.yaml"))
    assert cfg["cloud_provider"] == "self-managed"
    assert cfg["onprem_provisioner"] == "kubeconfig"
    assert "gcp_project_id" not in cfg
    assert not any(k.startswith("proxmox_") for k in cfg)


def test_proxmox_block_maps_to_state(tmp_path):
    example = yaml.safe_load((PLATFORM / "cli" / "deployment_configuration_onprem_example.yaml").read_text())
    example["infrastructure_deployment"]["onprem"]["provisioner"] = "proxmox"
    example["infrastructure_deployment"]["onprem"]["proxmox"]["sizes"] = {"worker": {"cores": 4}}
    example["infrastructure_deployment"]["gcp"] = {"project_id": "should-be-ignored"}
    f = tmp_path / "c.yaml"
    f.write_text(yaml.safe_dump(example))
    cfg = load_config_from_file(str(f))
    assert cfg["onprem_provisioner"] == "proxmox"
    assert cfg["proxmox_hosts"] == ["pve1", "pve2", "pve3"]
    assert cfg["proxmox_lb_pool"] == "192.168.10.50-192.168.10.54"
    assert cfg["secrets_proxmox_token_secret"].startswith("xxxxxxxx")
    assert cfg["proxmox_worker_cores"] == 4
    assert "gcp_project_id" not in cfg
    pc.build_cluster_config({**cfg, "customer": "acme"})


# ---------------------------------------------------------------- wizard


class FakeApi:
    def __init__(self, *_a, import_storages=("local",), used=(), **_k):
        self.import_storages = import_storages
        self.used = set(used)

    def version(self):
        return "9.3.1"

    def online_hosts(self):
        return ["pve1", "pve2"]

    def common_storages(self, hosts, content):
        names = {"import": self.import_storages, "images": ("local-lvm", "vm-data")}[content]
        return [Storage(n, frozenset({content}), n == "nfs", 100) for n in names]

    def bridges(self, host):
        return ["vmbr0"]

    def next_vmid(self):
        return 900

    def used_vmids(self):
        return self.used


def _wizard_state():
    cfg = {k: v for k, v in STATE.items() if k != "proxmox_image_storage_shared"}
    cfg[proxmox_wizard.SECRET_KEY] = "s3cret"
    cfg["proxmox_csi_storage"] = "vm-data"
    for role, prefix in (("controlplane", "proxmox_cp"), ("worker", "proxmox_worker")):
        for k, v in pc.NODE_SIZES[role].items():
            cfg[f"{prefix}_{k}"] = v
    return cfg


def test_wizard_accepts_complete_settings_without_prompting(monkeypatch):
    monkeypatch.setattr(proxmox_wizard, "ProxmoxApi", FakeApi)
    monkeypatch.setattr(proxmox_wizard, "safe_input", lambda *a, **k: pytest.fail(f"prompted: {a}"))
    monkeypatch.setattr(proxmox_wizard, "safe_select", lambda *a, **k: pytest.fail(f"prompted: {a}"))
    cfg = _wizard_state()
    assert proxmox_wizard.collect_proxmox_parameters(cfg) is True
    assert cfg["proxmox_image_storage_shared"] is False
    pc.build_cluster_config(cfg)


def test_wizard_explains_missing_import_storage(monkeypatch, capsys):
    monkeypatch.setattr(proxmox_wizard, "ProxmoxApi", lambda *a, **k: FakeApi(import_storages=()))
    cfg = _wizard_state()
    del cfg["proxmox_image_storage"]
    assert proxmox_wizard.collect_proxmox_parameters(cfg) is False
    assert "pvesm set local --content" in capsys.readouterr().out


def test_wizard_rejects_storage_missing_on_a_host(monkeypatch, capsys):
    monkeypatch.setattr(proxmox_wizard, "ProxmoxApi", FakeApi)
    cfg = {**_wizard_state(), "proxmox_vm_storage": "ceph"}
    assert proxmox_wizard.collect_proxmox_parameters(cfg) is False
    assert "'ceph'" in capsys.readouterr().out


def test_wizard_rejects_vmids_in_use(monkeypatch, capsys):
    monkeypatch.setattr(proxmox_wizard, "ProxmoxApi", lambda *a, **k: FakeApi(used={902}))
    monkeypatch.setattr(proxmox_wizard, "safe_input", lambda *a, **k: "902")
    assert proxmox_wizard.collect_proxmox_parameters(_wizard_state()) is False
    assert "VM IDs already in use: 902" in capsys.readouterr().out


def test_wizard_asks_network_again(monkeypatch):
    monkeypatch.setattr(proxmox_wizard, "ProxmoxApi", FakeApi)
    answers = iter(["192.168.10.0/24", "192.168.10.1", "1.1.1.1", "192.168.10.10",
                    "192.168.10.11,192.168.10.21,192.168.10.22,192.168.10.23", "192.168.10.50-192.168.10.54"])
    monkeypatch.setattr(proxmox_wizard, "safe_input", lambda *a, **k: next(answers))
    cfg = {**_wizard_state(), "proxmox_vip": "192.168.10.11"}
    assert proxmox_wizard.collect_proxmox_parameters(cfg) is True
    assert cfg["proxmox_vip"] == "192.168.10.10"


# ---------------------------------------------------------------- phase 1


def test_phase1_generate_only_renders_and_presets_later_phases(tmp_path, monkeypatch):
    from cli.main import DeploymentManager
    from cli.state import DeploymentState

    shutil.copytree(PLATFORM / "terraform" / "proxmox_cloud", tmp_path / "terraform" / "proxmox_cloud")
    monkeypatch.chdir(tmp_path)
    state = DeploymentState(path=str(tmp_path / "state.json"), record_progress=False)
    state.config.update(STATE, cloud_provider="self-managed", onprem_provisioner="proxmox")
    state.config[proxmox_wizard.SECRET_KEY] = "s3cret"
    monkeypatch.setattr(proxmox_wizard, "ProxmoxApi", lambda *a, **k: pytest.fail("contacted Proxmox"))

    manager = DeploymentManager(state, dry_run=True)
    assert manager._deploy_onprem_infrastructure() is True
    assert state.infrastructure_deployed is True
    assert state.config["infra_external_ip"] == "192.168.10.54"
    assert state.config["object_storage_class"] == pc.OBJECT_STORAGE_CLASS
    assert state.config["onprem_storage_class"] == pc.DEFAULT_STORAGE_CLASS
    assert state.config["onprem_cluster_name"] == "fast2dev-acme"
    assert (tmp_path / pc.TERRAGRUNT_DIR / "defaults.yaml").is_file()


def test_existing_kubeconfig_installs_keep_their_path(monkeypatch):
    from cli.main import DeploymentManager

    state = type("S", (), {"config": {"onprem_provisioner": "kubeconfig"}, "save_state": lambda self: None})()
    manager = DeploymentManager.__new__(DeploymentManager)
    manager.state = state
    assert manager._onprem_provisioner() == "kubeconfig"


# ---------------------------------------------------------------- review fixes


def test_cleanup_keeps_state_of_every_customer(tmp_path, monkeypatch):
    shutil.copytree(PLATFORM / "terraform" / "proxmox_cloud", tmp_path / "terraform" / "proxmox_cloud")
    monkeypatch.chdir(tmp_path)
    unit = tmp_path / pc.BI_PLATFORM_DIR / "01-talos-vms" / ".terraform"
    for customer in ("acme", "other"):
        (unit / customer / "01-talos-vms").mkdir(parents=True)
        (unit / customer / "01-talos-vms" / "terraform.tfstate").write_text("{}")
    (unit / "providers").mkdir()
    (unit / "terraform.tfstate").write_text("backend metadata")
    (unit.parent / ".terragrunt-cache").mkdir()
    pc.ProxmoxCloudManager(dict(STATE), "s3cret", dry_run=True).cleanup_caches()
    assert (unit / "acme" / "01-talos-vms" / "terraform.tfstate").exists()
    assert (unit / "other" / "01-talos-vms" / "terraform.tfstate").exists()
    assert not (unit / "providers").exists()
    assert not (unit / "terraform.tfstate").exists()
    assert not (unit.parent / ".terragrunt-cache").exists()


def test_missing_provider_block_does_not_fall_back_to_another(tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text(yaml.safe_dump({
        "basic": {"customer": "acme", "cloud_provider": "self-managed"},
        "infrastructure_deployment": {"gcp": {"project_id": "x", "billing_account_id": "y"}},
    }))
    cfg = load_config_from_file(str(f))
    assert not any(k.startswith("gcp_") for k in cfg)


def test_tls_is_verified_unless_chosen(monkeypatch):
    assert pc.build_cluster_config({k: v for k, v in STATE.items() if k != "proxmox_insecure"})["proxmox_insecure"] is False
    seen = {}
    monkeypatch.setattr(proxmox_wizard, "safe_select", lambda prompt, choices, default=None: seen.setdefault("d", default))
    monkeypatch.setattr(proxmox_wizard, "ProxmoxApi", FakeApi)
    cfg = {k: v for k, v in _wizard_state().items() if k != "proxmox_insecure"}
    proxmox_wizard.connect(cfg)
    assert seen["d"] == "Yes, verify TLS" and cfg["proxmox_insecure"] is False


def test_numbers_are_asked_again(monkeypatch):
    answers = iter(["three", "0", "3"])
    monkeypatch.setattr(proxmox_wizard, "safe_input", lambda *a, **k: next(answers))
    assert proxmox_wizard._ask_int("Worker nodes", minimum=1) == 3


def test_wrong_gateway_is_asked_again(monkeypatch):
    monkeypatch.setattr(proxmox_wizard, "ProxmoxApi", FakeApi)
    answers = iter(["192.168.10.0/24", "192.168.10.1", "1.1.1.1", "192.168.10.10",
                    "192.168.10.11,192.168.10.21,192.168.10.22,192.168.10.23", "192.168.10.50-192.168.10.54"])
    monkeypatch.setattr(proxmox_wizard, "safe_input", lambda *a, **k: next(answers))
    cfg = {**_wizard_state(), "proxmox_gateway": "192.168.99.1"}
    assert proxmox_wizard.collect_proxmox_parameters(cfg) is True
    assert cfg["proxmox_gateway"] == "192.168.10.1"

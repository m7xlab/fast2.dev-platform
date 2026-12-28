"""Phase 1 for Proxmox VE: create a Talos Kubernetes cluster with Terragrunt.

The installer keeps every Proxmox setting in the deployment state (``proxmox_*`` keys).
``build_cluster_config`` turns them into ``terraform/proxmox_cloud/terragrunt/defaults.yaml``,
which the Terragrunt units read. The API token secret is passed only through environment
variables, never written to a file.
"""
from __future__ import annotations

import ipaddress
import logging
import os
import shutil
from pathlib import Path

import yaml

from deployers.clouds.terragrunt_progress import run_with_progress

TERRAFORM_DIR = Path("terraform/proxmox_cloud")
TERRAGRUNT_DIR = TERRAFORM_DIR / "terragrunt"
BI_PLATFORM_DIR = TERRAGRUNT_DIR / "bi-platform"
CLUSTER_UNIT_DIR = BI_PLATFORM_DIR / "02-talos-cluster"
KUBECONFIG_PATH = str(CLUSTER_UNIT_DIR / "kubeconfig")
TALOSCONFIG_PATH = str(CLUSTER_UNIT_DIR / "talosconfig")

DEFAULT_STORAGE_CLASS = "proxmox-default"
OBJECT_STORAGE_CLASS = "proxmox-xfs"

TALOS_VERSION = "v1.14.8"
KUBERNETES_VERSION = "1.37.4"
ADDON_VERSIONS = {
    "cilium": "1.20.6",
    "cilium_cli": "v0.20.3",
    "proxmox_ccm": "v0.16.1",
    "proxmox_csi": "v0.23.0",
    "kubelet_serving_cert_approver": "v0.12.1",
    "metrics_server": "v0.9.2",
    "etcd_backup_image": "alpine:3.22",
}

NODE_SIZES = {
    "controlplane": {"cores": 4, "memory_gb": 8, "disk_gb": 40},
    "worker": {"cores": 8, "memory_gb": 24, "disk_gb": 100},
}


class ProxmoxConfigError(ValueError):
    """The Proxmox settings in the deployment state are incomplete or inconsistent."""


def parse_ip_range(value: str) -> tuple[str, str]:
    """``"10.0.0.50-10.0.0.54"`` -> (start, stop)."""
    start, sep, stop = (value or "").partition("-")
    if not sep:
        raise ProxmoxConfigError(f"IP range must look like <first>-<last>, got '{value}'")
    a, b = ipaddress.ip_address(start.strip()), ipaddress.ip_address(stop.strip())
    if int(b) < int(a):
        raise ProxmoxConfigError(f"IP range '{value}' ends before it starts")
    return str(a), str(b)


def validate_network(cidr: str, gateway: str, vip: str, node_ips: list[str], lb_pool: str) -> list[str]:
    """Return a list of problems with the node network plan (empty when it is valid)."""
    problems: list[str] = []
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return [f"'{cidr}' is not a network CIDR"]

    def inside(label: str, ip: str) -> ipaddress.IPv4Address | None:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            problems.append(f"{label} '{ip}' is not an IP address")
            return None
        if addr not in net:
            problems.append(f"{label} {ip} is outside {net}")
        elif addr in (net.network_address, net.broadcast_address):
            problems.append(f"{label} {ip} is the network or broadcast address of {net}")
        return addr

    gw = inside("Gateway", gateway)
    taken: dict[ipaddress.IPv4Address, str] = {}
    if gw is not None:
        taken[gw] = "the gateway"
    for label, ip in [("API VIP", vip)] + [(f"Node IP {i + 1}", ip) for i, ip in enumerate(node_ips)]:
        addr = inside(label, ip)
        if addr is None:
            continue
        if addr in taken:
            problems.append(f"{label} {ip} is already used by {taken[addr]}")
        taken[addr] = label

    try:
        start, stop = parse_ip_range(lb_pool)
    except (ProxmoxConfigError, ValueError) as exc:
        problems.append(f"LoadBalancer pool: {exc}")
        return problems
    first, last = inside("LoadBalancer pool start", start), inside("LoadBalancer pool end", stop)
    if first is not None and last is not None:
        for addr, owner in taken.items():
            if int(first) <= int(addr) <= int(last):
                problems.append(f"LoadBalancer pool {lb_pool} contains {addr} ({owner})")
    return problems


def build_nodes(customer: str, hosts: list[str], node_ips: list[str], control_planes: int,
                workers: int, vmid_start: int, sizes: dict | None = None) -> dict:
    """Node map for the Terragrunt units. Control planes come first; nodes are spread over hosts."""
    if control_planes not in (1, 3):
        raise ProxmoxConfigError("Control planes must be 1 or 3")
    if workers < 1:
        raise ProxmoxConfigError("At least one worker is required")
    if not hosts:
        raise ProxmoxConfigError("At least one Proxmox host is required")
    total = control_planes + workers
    if len(node_ips) != total:
        raise ProxmoxConfigError(f"{total} node IPs are needed, got {len(node_ips)}")
    sizes = sizes or NODE_SIZES
    nodes = {}
    for i in range(total):
        role = "controlplane" if i < control_planes else "worker"
        number = i + 1 if role == "controlplane" else i - control_planes + 1
        name = f"{customer}-{'cp' if role == 'controlplane' else 'w'}{number:02d}"
        size = sizes[role]
        nodes[name] = {
            "role": role,
            "host": hosts[i % len(hosts)],
            "vm_id": vmid_start + i,
            "ip": node_ips[i],
            "cores": int(size["cores"]),
            "memory_mib": int(size["memory_gb"]) * 1024,
            "disk_gb": int(size["disk_gb"]),
        }
    return nodes


def _api_base(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if url.endswith("/api2/json"):
        url = url[: -len("/api2/json")]
    if not url.startswith("https://"):
        raise ProxmoxConfigError(f"Proxmox API URL must start with https://, got '{url}'")
    return url


def node_ips_from_state(config: dict) -> list[str]:
    ips = config.get("proxmox_node_ips") or []
    return [ip.strip() for ip in (ips.split(",") if isinstance(ips, str) else ips) if ip.strip()]


def build_cluster_config(config: dict) -> dict:
    """Translate the ``proxmox_*`` state keys into defaults.yaml for the Terragrunt units."""
    required = ["customer", "proxmox_api_url", "proxmox_token_id", "proxmox_hosts", "proxmox_image_storage",
                "proxmox_vm_storage", "proxmox_network_cidr", "proxmox_gateway", "proxmox_vip",
                "proxmox_node_ips", "proxmox_lb_pool", "proxmox_vmid_start"]
    missing = [k for k in required if config.get(k) in (None, "", [])]
    if missing:
        raise ProxmoxConfigError(f"Missing Proxmox settings: {', '.join(missing)}")

    customer = config["customer"]
    hosts = config["proxmox_hosts"]
    hosts = [h.strip() for h in (hosts.split(",") if isinstance(hosts, str) else hosts) if h.strip()]
    node_ips = node_ips_from_state(config)
    dns = config.get("proxmox_dns_servers") or ["1.1.1.1", "8.8.8.8"]
    dns = [d.strip() for d in (dns.split(",") if isinstance(dns, str) else dns) if d.strip()]

    problems = validate_network(config["proxmox_network_cidr"], config["proxmox_gateway"],
                                config["proxmox_vip"], node_ips, config["proxmox_lb_pool"])
    if problems:
        raise ProxmoxConfigError("; ".join(problems))
    lb_start, lb_stop = parse_ip_range(config["proxmox_lb_pool"])

    sizes = {
        role: {k: config.get(f"proxmox_{'cp' if role == 'controlplane' else 'worker'}_{k}", v)
               for k, v in defaults.items()}
        for role, defaults in NODE_SIZES.items()
    }
    nodes = build_nodes(customer, hosts, node_ips, int(config.get("proxmox_control_planes", 1)),
                        int(config.get("proxmox_workers", 3)), int(config["proxmox_vmid_start"]), sizes)
    vlan = config.get("proxmox_vlan_id")
    return {
        "customer": customer,
        "cluster_name": f"fast2dev-{customer}",
        "talos_version": config.get("proxmox_talos_version") or TALOS_VERSION,
        "kubernetes_version": config.get("proxmox_kubernetes_version") or KUBERNETES_VERSION,
        "versions": dict(ADDON_VERSIONS),
        "proxmox_api_url": f"{_api_base(config['proxmox_api_url'])}/api2/json",
        "proxmox_token_id": config["proxmox_token_id"],
        "proxmox_insecure": bool(config.get("proxmox_insecure", False)),
        "image_storage": config["proxmox_image_storage"],
        "image_storage_shared": bool(config.get("proxmox_image_storage_shared", False)),
        "vm_storage": config["proxmox_vm_storage"],
        "csi_storage": config.get("proxmox_csi_storage") or config["proxmox_vm_storage"],
        "bridge": config.get("proxmox_bridge") or "vmbr0",
        "vlan_id": int(vlan) if vlan not in (None, "", "none") else None,
        "interface": config.get("proxmox_interface") or "ens18",
        "network_prefix": ipaddress.ip_network(config["proxmox_network_cidr"], strict=False).prefixlen,
        "gateway": config["proxmox_gateway"],
        "dns_servers": dns,
        "vip": config["proxmox_vip"],
        "lb_pool_start": lb_start,
        "lb_pool_stop": lb_stop,
        "nodes": nodes,
        "terraform_modules": config.get("terraform_modules", "local"),
        "terraform_modules_local_path": "",
    }


def terragrunt_env(api_url: str, token_id: str, token_secret: str, insecure: bool) -> dict:
    """Environment for Terragrunt: provider credentials and the CCM/CSI token secret."""
    if not token_secret:
        raise ProxmoxConfigError("The Proxmox API token secret is missing")
    env = os.environ.copy()
    env.update({
        "PROXMOX_VE_ENDPOINT": _api_base(api_url),
        "PROXMOX_VE_API_TOKEN": f"{token_id}={token_secret}",
        "PROXMOX_VE_INSECURE": "true" if insecure else "false",
        "TF_VAR_proxmox_token_secret": token_secret,
    })
    return env


class ProxmoxCloudManager:
    """Render the Terragrunt inputs and run ``terragrunt apply --all``."""

    def __init__(self, config: dict, token_secret: str, logger: logging.Logger | None = None,
                 dry_run: bool = False) -> None:
        self.config = config
        self.token_secret = token_secret
        self.logger = logger or logging.getLogger(__name__)
        self.dry_run = dry_run
        self.cluster = build_cluster_config(config)

    def render(self) -> None:
        defaults = TERRAGRUNT_DIR / "defaults.yaml"
        defaults.write_text(yaml.safe_dump(self.cluster, sort_keys=False))
        shutil.copyfile(TERRAFORM_DIR / "templates" / "root.hcl_template", BI_PLATFORM_DIR / "root.hcl")
        self.logger.info("Rendered %s and %s", defaults, BI_PLATFORM_DIR / "root.hcl")

    def cleanup_caches(self) -> None:
        """Remove Terragrunt caches, provider downloads and lock files.

        ``.terraform/<customer>/`` holds the local state of every customer and is never removed;
        only the provider/module cache and backend metadata next to it are."""
        for root, dirs, files in os.walk(TERRAGRUNT_DIR, topdown=False):
            for name in dirs:
                path = os.path.join(root, name)
                if name == ".terragrunt-cache":
                    shutil.rmtree(path, ignore_errors=True)
                elif name == ".terraform":
                    for entry in os.scandir(path):
                        if entry.name in ("providers", "modules"):
                            shutil.rmtree(entry.path, ignore_errors=True)
                        elif entry.is_file():
                            os.remove(entry.path)
            for name in files:
                if name == ".terraform.lock.hcl":
                    os.remove(os.path.join(root, name))

    def apply(self) -> bool:
        self.render()
        if self.dry_run:
            print(f"[GENERATE-ONLY] Terragrunt inputs rendered in {TERRAGRUNT_DIR}; apply skipped")
            return True
        env = terragrunt_env(self.cluster["proxmox_api_url"], self.cluster["proxmox_token_id"],
                             self.token_secret, self.cluster["proxmox_insecure"])
        self.cleanup_caches()
        try:
            result = run_with_progress(
                ["terragrunt", "apply", "--all", "--parallelism=1", "--non-interactive",
                 "--no-color", "--log-format=json", "--log-level=info"],
                cwd=str(TERRAGRUNT_DIR), env=env,
            )
        finally:
            self.cleanup_caches()
        if result.returncode != 0:
            self.logger.error("terragrunt apply failed:\n%s", result.stdout[-4000:])
            return False
        return Path(KUBECONFIG_PATH).exists()

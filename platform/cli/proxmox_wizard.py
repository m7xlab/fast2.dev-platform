"""Wizard questions for the Proxmox VE (Talos) Phase-1 target.

Every answer is stored in the deployment state as a ``proxmox_*`` key and asked only
when it is missing, so a configuration file or a resumed run skips it. Choices are read
from the user's Proxmox API; defaults exist on any Proxmox install.
"""
from __future__ import annotations

import ipaddress

import click

from cli.wizard import masked_text, safe_input, safe_select
from deployers.clouds.proxmox_cloud import NODE_SIZES, node_ips_from_state, validate_network
from utils.proxmox_api import ProxmoxApi, ProxmoxApiError

SECRET_KEY = "secrets_proxmox_token_secret"


def _split(value) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [v.strip() for v in str(value or "").split(",") if v.strip()]


def _ask_int(prompt: str, default: str = "", allow_empty: bool = False, minimum: int = 0) -> int | None:
    """Prompt until the answer is a whole number (or empty when allowed)."""
    for _ in range(3):
        answer = safe_input(prompt, default=default, required=not allow_empty).strip()
        if allow_empty and not answer:
            return None
        if answer.isdigit() and int(answer) >= minimum:
            return int(answer)
        click.echo(f"❌ '{answer}' is not a whole number{f' of at least {minimum}' if minimum else ''}.")
    raise click.ClickException(f"No valid answer for: {prompt}")


def _ask(cfg: dict, key: str, prompt: str, default: str = "", required: bool = True) -> str:
    if cfg.get(key) not in (None, ""):
        return cfg[key]
    cfg[key] = safe_input(prompt, default=default, required=required).strip()
    return cfg[key]


def _choose_storage(cfg: dict, key: str, prompt: str, options: list, preferred: str) -> str | None:
    names = [s.name for s in options]
    if cfg.get(key):
        if cfg[key] not in names:
            click.echo(f"❌ Storage '{cfg[key]}' ({key}) is not available on every chosen host: {', '.join(names) or 'none'}")
            return None
        return cfg[key]
    if not names:
        return None
    default = preferred if preferred in names else names[0]
    labels = [f"{s.name} ({'shared' if s.shared else 'per host'}, {s.avail_gb} GB free)" for s in options]
    picked = safe_select(prompt, labels, default=labels[names.index(default)])
    cfg[key] = names[labels.index(picked)] if picked in labels else default
    return cfg[key]


def connect(cfg: dict) -> ProxmoxApi | None:
    url = _ask(cfg, "proxmox_api_url", "Proxmox API URL (for example https://pve.example.com:8006)")
    token_id = _ask(cfg, "proxmox_token_id", "Proxmox API token ID (user@realm!token)")
    if not cfg.get(SECRET_KEY):
        cfg[SECRET_KEY] = masked_text("Proxmox API token secret").strip()
    if "proxmox_insecure" not in cfg:
        cfg["proxmox_insecure"] = safe_select(
            "Does the Proxmox API use a certificate from a trusted CA?",
            ["Yes, verify TLS", "No, self-signed (skip TLS verification)"],
            default="Yes, verify TLS",
        ).startswith("No")
    api = ProxmoxApi(url, token_id, cfg.get(SECRET_KEY, ""), verify_tls=not cfg["proxmox_insecure"])
    try:
        click.echo(f"✅ Connected to Proxmox VE {api.version()}")
    except ProxmoxApiError as exc:
        click.echo(f"❌ {exc}")
        if "not trusted" in str(exc):
            cfg.pop("proxmox_insecure", None)
        return None
    return api


def collect_proxmox_parameters(cfg: dict) -> bool:
    """Ask for every missing Proxmox setting. Returns False when the plan cannot work."""
    click.echo("\n📋 Proxmox VE (Talos) cluster")
    api = connect(cfg)
    if api is None:
        return False

    try:
        online = api.online_hosts()
        if not cfg.get("proxmox_hosts"):
            cfg["proxmox_hosts"] = safe_input(
                f"Proxmox hosts for the cluster VMs, comma-separated (online: {', '.join(online)})",
                default=",".join(online), required=True)
        hosts = _split(cfg["proxmox_hosts"])
        offline = [h for h in hosts if h not in online]
        if offline:
            click.echo(f"❌ Not online on this Proxmox: {', '.join(offline)}")
            return False
        cfg["proxmox_hosts"] = hosts

        if "proxmox_control_planes" not in cfg:
            cfg["proxmox_control_planes"] = int(safe_select(
                "Control-plane nodes (3 for high availability):", ["1", "3"], default="1"))
        if "proxmox_workers" not in cfg:
            cfg["proxmox_workers"] = _ask_int("Worker nodes", default="3", minimum=1)

        image_options = api.common_storages(hosts, "import")
        if not _choose_storage(cfg, "proxmox_image_storage", "Storage for the Talos disk image:", image_options, "local"):
            click.echo("❌ No storage on every chosen host accepts disk images for import.")
            click.echo("   Enable the 'import' content type on a storage, for example on 'local':")
            click.echo("     pvesm set local --content iso,vztmpl,backup,import")
            click.echo("   (keep the content types it already has; check them with 'pvesm status'.)")
            return False
        cfg["proxmox_image_storage_shared"] = next(
            s.shared for s in image_options if s.name == cfg["proxmox_image_storage"])

        disk_options = api.common_storages(hosts, "images")
        if not _choose_storage(cfg, "proxmox_vm_storage", "Storage for VM disks:", disk_options, "local-lvm"):
            click.echo("❌ No storage on every chosen host accepts VM disks (content type 'images').")
            return False
        if not _choose_storage(cfg, "proxmox_csi_storage", "Storage for Kubernetes volumes:", disk_options,
                               cfg["proxmox_vm_storage"]):
            return False

        if not cfg.get("proxmox_bridge"):
            bridges = api.bridges(hosts[0])
            cfg["proxmox_bridge"] = safe_select("Network bridge:", bridges or ["vmbr0"],
                                                default="vmbr0" if "vmbr0" in bridges else None)
        if "proxmox_vlan_id" not in cfg:
            cfg["proxmox_vlan_id"] = _ask_int("VLAN tag (empty for none)", allow_empty=True, minimum=1)

        used = api.used_vmids()
        if not cfg.get("proxmox_vmid_start"):
            cfg["proxmox_vmid_start"] = _ask_int("First VM ID", default=str(api.next_vmid()), minimum=100)
    except ProxmoxApiError as exc:
        click.echo(f"❌ {exc}")
        return False

    total = int(cfg["proxmox_control_planes"]) + int(cfg["proxmox_workers"])
    for attempt in range(3):
        start = int(cfg["proxmox_vmid_start"])
        taken = sorted(used.intersection(range(start, start + total)))
        if not taken:
            break
        click.echo(f"❌ VM IDs already in use: {', '.join(map(str, taken))}. Choose another first VM ID.")
        if attempt == 2:
            return False
        cfg["proxmox_vmid_start"] = _ask_int("First VM ID", default=str(max(used) + 1), minimum=100)

    for attempt in range(3):
        if _collect_network(cfg, total):
            break
        if attempt == 2:
            return False
        click.echo("   Enter the network settings again.")

    if "proxmox_cp_cores" not in cfg:
        cp, w = NODE_SIZES["controlplane"], NODE_SIZES["worker"]
        keep = safe_select(
            f"VM sizes: control plane {cp['cores']} vCPU / {cp['memory_gb']} GB RAM / {cp['disk_gb']} GB disk, "
            f"worker {w['cores']} vCPU / {w['memory_gb']} GB RAM / {w['disk_gb']} GB disk",
            ["Use these sizes", "Change sizes"], default="Use these sizes")
        for role, prefix in (("controlplane", "proxmox_cp"), ("worker", "proxmox_worker")):
            for k, v in NODE_SIZES[role].items():
                label = {"cores": "vCPU", "memory_gb": "RAM (GB)", "disk_gb": "disk (GB)"}[k]
                cfg[f"{prefix}_{k}"] = v if keep == "Use these sizes" else _ask_int(
                    f"{'Control plane' if role == 'controlplane' else 'Worker'} {label}", default=str(v), minimum=1)
    return True


def _collect_network(cfg: dict, total: int) -> bool:
    cidr = _ask(cfg, "proxmox_network_cidr", "Node network CIDR (for example 192.168.10.0/24)")
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        net = None
    if net is None or net.prefixlen > 29:
        click.echo(f"❌ '{cidr}' is not a node network CIDR (for example 192.168.10.0/24)")
        cfg.pop("proxmox_network_cidr", None)
        return False
    _ask(cfg, "proxmox_gateway", "Default gateway", default=str(next(iter(net.hosts()))))
    if not cfg.get("proxmox_dns_servers"):
        cfg["proxmox_dns_servers"] = _split(safe_input("DNS servers, comma-separated", default="1.1.1.1,8.8.8.8"))
    _ask(cfg, "proxmox_vip", "Kubernetes API virtual IP (a free IP in the node network)")
    if not cfg.get("proxmox_node_ips"):
        cfg["proxmox_node_ips"] = _split(safe_input(
            f"{total} node IPs, comma-separated, control planes first", required=True))
    _ask(cfg, "proxmox_lb_pool", "LoadBalancer IP range, for example 192.168.10.50-192.168.10.54 "
                                 "(the last IP is used by the platform ingress)")

    node_ips = node_ips_from_state(cfg)
    problems = validate_network(cfg["proxmox_network_cidr"], cfg["proxmox_gateway"], cfg["proxmox_vip"],
                                node_ips, cfg["proxmox_lb_pool"])
    if len(node_ips) != total:
        problems.append(f"{total} node IPs are needed, got {len(node_ips)}")
    if problems:
        for p in problems:
            click.echo(f"❌ {p}")
        for key in ("proxmox_network_cidr", "proxmox_gateway", "proxmox_dns_servers", "proxmox_vip",
                    "proxmox_node_ips", "proxmox_lb_pool"):
            cfg.pop(key, None)
        return False
    return True

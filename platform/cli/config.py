"""
Configuration file loaders.

The deployer reads a YAML file (``cli/deployment_configuration_*.yaml``)
and the loaders here transform it from the human-friendly nested
structure into the flat key/value form the
:class:`cli.state.DeploymentState` stores.

Re-exports
----------
:func:`load_config_from_file` is the only public entry point. It is
also re-exported from :mod:`cli.main` for backwards compatibility.
"""

from __future__ import annotations

import click
import yaml

from cli.wizard import validate_customer_name_strict
from utils.environment_profiles import resolve_environment


def _normalize_cloud_provider(value: str) -> str:
    """'onprem' and 'on-prem' are accepted as 'self-managed', the value the installer uses."""
    return "self-managed" if value in ("onprem", "on-prem", "on-premises") else value


def _selected_infrastructure(infra: dict, cloud_provider: str) -> dict:
    """Keep only the infrastructure block of the chosen cloud provider.

    A configuration may list every provider (``gcp: {enabled: false}`` ...); without this the
    first block present would win, whatever ``cloud_provider`` says."""
    key = {"gcp": "gcp", "aws": "aws", "azure": "azure", "self-managed": "onprem"}.get(cloud_provider)
    if key:
        return {key: infra[key]} if key in infra else {}
    return infra


_PROXMOX_KEYS = {
    "api_url": "proxmox_api_url", "token_id": "proxmox_token_id", "insecure": "proxmox_insecure",
    "hosts": "proxmox_hosts", "control_planes": "proxmox_control_planes", "workers": "proxmox_workers",
    "image_storage": "proxmox_image_storage", "vm_storage": "proxmox_vm_storage",
    "csi_storage": "proxmox_csi_storage", "bridge": "proxmox_bridge", "vlan_id": "proxmox_vlan_id",
    "network_cidr": "proxmox_network_cidr", "gateway": "proxmox_gateway",
    "dns_servers": "proxmox_dns_servers", "vip": "proxmox_vip", "node_ips": "proxmox_node_ips",
    "lb_pool": "proxmox_lb_pool", "vmid_start": "proxmox_vmid_start",
}


def _proxmox_settings(p: dict) -> dict:
    """``infrastructure_deployment.onprem.proxmox`` -> ``proxmox_*`` state keys (only keys that are set)."""
    out = {}
    for src, dst in _PROXMOX_KEYS.items():
        value = p.get(src)
        if isinstance(value, str):
            value = _strip_asterisks(value)
        if value not in (None, ""):
            out[dst] = value
    if p.get("token_secret"):
        out["secrets_proxmox_token_secret"] = _strip_asterisks(str(p["token_secret"]))
    for role, prefix in (("controlplane", "proxmox_cp"), ("worker", "proxmox_worker")):
        for k, v in ((p.get("sizes") or {}).get(role) or {}).items():
            if k in ("cores", "memory_gb", "disk_gb"):
                out[f"{prefix}_{k}"] = int(v)
    return out


def _strip_asterisks(value):
    """Remove the example-value marker ``*`` from a YAML string."""
    if isinstance(value, str):
        return value.replace("*", "")
    return value


WAREHOUSE_CONFIG_KEYS = (
    "snowflake_account",
    "snowflake_user",
    "snowflake_warehouse",
    "snowflake_database",
    "snowflake_password",
    "redshift_host",
    "redshift_port",
    "redshift_database",
    "redshift_user",
    "redshift_password",
    "motherduck_token",
    "motherduck_database",
)

FINOPS_CONFIG_KEYS = (
    "enabled",
    "output_project",
    "report_time_zone",
    "schedule",
    "per_billed_tb_price",
    "billing_export_enabled",
    "billing_export_project",
    "billing_export_dataset",
    "billing_export_table",
    "billing_export_project_ids",
    "audit_logs_enabled",
    "audit_logs_project",
    "audit_logs_dataset",
    "audit_logs_table",
)


def load_config_from_file(config_file: str) -> dict:
    """Load and transform a deployment configuration YAML file.

    The YAML has a human-friendly nested structure (``basic``,
    ``infrastructure_deployment``, ``secrets``, ``infrastructure_services``,
    ``data_services``, ``finalization``, ``deployment``). The
    :class:`DeploymentState` expects a flat ``key: value`` mapping
    with names like ``gcp_billing_account_id``. This function does
    the transformation.

    Raises ``click.Abort`` on parse error and ``ValueError`` on an invalid
    customer name.
    """
    try:
        with open(config_file, "r") as f:
            config_data = yaml.safe_load(f)
    except Exception as e:
        click.echo(f"❌ Error loading configuration file: {e}")
        raise click.Abort()

    transformed: dict = {}

    # ---- basic --------------------------------------------------------
    if "basic" in config_data:
        basic = config_data["basic"]
        customer = _strip_asterisks(basic.get("customer", ""))
        if customer:
            try:
                validate_customer_name_strict(customer)
            except Exception as e:
                raise ValueError(str(e))
        transformed.update({
            "customer": customer,
            "user_email": _strip_asterisks(basic.get("user_email", "")),
            "cloud_provider": _normalize_cloud_provider(_strip_asterisks(basic.get("cloud_provider", ""))),
            "project_region": _strip_asterisks(basic.get("project_region", "")),
            "domain_name": _strip_asterisks(basic.get("domain_name", "")),
        })
        environment = _strip_asterisks(basic.get("environment", ""))
        if environment:
            transformed["platform_environment"] = resolve_environment(environment)

    # ---- infrastructure ----------------------------------------------
    if "infrastructure_deployment" in config_data:
        infra = _selected_infrastructure(config_data["infrastructure_deployment"],
                                         transformed.get("cloud_provider", ""))
        if "gcp" in infra:
            g = infra["gcp"]
            transformed.update({
                "gcp_deployment_type": g.get("deployment_type", "basic"),
                "gcp_billing_account_id": _strip_asterisks(g.get("billing_account_id", "")),
                "gcp_parent_folder": _strip_asterisks(g.get("parent_folder", "")),
                "gcp_whitelisted_ips": g.get("whitelisted_ips")
                    if isinstance(g.get("whitelisted_ips", ""), list)
                    else _strip_asterisks(g.get("whitelisted_ips", "")),
                "gcp_cidr_block": g.get("cidr_block", ""),
                "gcp_cluster_ipv4_cidr_block": g.get("cluster_ipv4_cidr_block", ""),
                "gcp_services_ipv4_cidr_block": g.get("services_ipv4_cidr_block", ""),
                "gcp_private_service_connect_cidr": g.get("private_service_connect_cidr", ""),
                "gcp_lb_subnet_cidr": g.get("lb_subnet_cidr", ""),
                "gcp_kubernetes_version": g.get("kubernetes_version", ""),
                "gcp_gke_machine_type": g.get("gke_machine_type", ""),
                "gcp_gke_spot": g.get("gke_spot", ""),
                "gcp_k8s_master_ipv4_cidr_block": g.get("k8s_master_ipv4_cidr_block", ""),
                "gcp_shared_host": g.get("shared_host", ""),
                "gcp_terraform_state": g.get("terraform_state"),
                "gcp_state_project": _strip_asterisks(g.get("state_project", "")),
                "gcp_state_location": _strip_asterisks(g.get("state_location", "")),
                "gcp_state_bucket": _strip_asterisks(g.get("state_bucket", "")),
                "gcp_gke_deployment_type": g.get("gke_deployment_type"),
                "gcp_project_id": _strip_asterisks(g.get("project_id", "")),
            })
        elif "aws" in infra:
            a = infra["aws"]
            transformed.update({
                "aws_deployment_type": _strip_asterisks(a.get("deployment_type", "basic")),
                "aws_access_key_id": _strip_asterisks(a.get("aws_access_key_id", "")),
                "aws_secret_access_key": _strip_asterisks(a.get("aws_secret_access_key", "")),
                "aws_session_token": _strip_asterisks(a.get("aws_session_token", "")),
                "aws_profile": _strip_asterisks(a.get("aws_profile", "")),
                "aws_region": _strip_asterisks(a.get("aws_region", "")),
                "aws_vpc_cidr": a.get("vpc_cidr", ""),
                "aws_cluster_name": _strip_asterisks(a.get("cluster_name", "")),
                "aws_cluster_version": _strip_asterisks(str(a.get("cluster_version", "1.32"))),
                "aws_eks_capacity_type": _strip_asterisks(a.get("capacity_type", "SPOT")),
                "aws_eks_desired_size": a.get("desired_capacity", 6),
                "aws_eks_max_size": a.get("max_capacity", 10),
                "aws_eks_min_size": a.get("min_capacity", 6),
                "aws_parent_dns_provider": _strip_asterisks(a.get("parent_dns_provider", "route53")),
                "aws_parent_dns_zone_name": _strip_asterisks(a.get("parent_dns_zone_name", "")),
                "aws_terraform_state": _strip_asterisks(a.get("terraform_state", "local")),
            })
        elif "azure" in infra:
            az = infra["azure"]
            transformed.update({
                "azure_subscription_id": _strip_asterisks(az.get("subscription_id", "")),
                "azure_tenant_id": _strip_asterisks(az.get("tenant_id", "")),
                "azure_client_id": _strip_asterisks(az.get("client_id", "")),
                "azure_client_secret": _strip_asterisks(az.get("client_secret", "")),
                "azure_resource_group": _strip_asterisks(az.get("resource_group", "")),
                "azure_location": _strip_asterisks(az.get("location", "")),
                "azure_vnet_cidr": az.get("vnet_cidr", ""),
                "azure_subnet_cidr": az.get("subnet_cidr", ""),
                "azure_vm_size": az.get("vm_size", ""),
            })
        elif "onprem" in infra:
            o = infra["onprem"]
            transformed.update({
                "onprem_kubeconfig_path": _strip_asterisks(o.get("kubeconfig_path", "")),
                "onprem_cluster_name": _strip_asterisks(o.get("cluster_name", "")),
                "onprem_storage_class": _strip_asterisks(o.get("storage_class", "")),
            })
            provisioner = _strip_asterisks(o.get("provisioner", "")) or "kubeconfig"
            transformed["onprem_provisioner"] = provisioner
            if provisioner == "proxmox":
                transformed.update(_proxmox_settings(o.get("proxmox") or {}))

    # ---- secrets -------------------------------------------------------
    if "secrets" in config_data:
        s = config_data["secrets"]
        transformed.update({
            "secrets_data_analysis_platform": _strip_asterisks(s.get("data_analysis_platform", "")),
            "secrets_data_warehouse_platform": _strip_asterisks(s.get("data_warehouse_platform", "")),
            "secrets_orchestrator_platform": _strip_asterisks(s.get("orchestrator_platform", "")),
            "secrets_git_provider": _strip_asterisks(s.get("git_provider", "")),
            "secrets_dag_repo_url": _strip_asterisks(s.get("dag_repo_url", "")),
            "secrets_data_repo_url": _strip_asterisks(s.get("data_repo_url", "")),
            "secrets_data_repo_main_branch": _strip_asterisks(s.get("data_repo_main_branch", "")),
            "secrets_repo_access_method": _strip_asterisks(s.get("repo_access_method", "")),
            "secrets_git_provider_access_token": s.get("git_provider_access_token", ""),
            "secrets_smtp_host": s.get("smtp_host", ""),
            "secrets_smtp_port": s.get("smtp_port", ""),
            "secrets_smtp_username": s.get("smtp_username", ""),
            "secrets_smtp_password": s.get("smtp_password", ""),
            "secrets_platform_admin_username": s.get("platform_admin_username", ""),
            "secrets_platform_admin_email": s.get("platform_admin_email", ""),
            "secrets_platform_admin_password": s.get("platform_admin_password", ""),
            **{
                f"secrets_{key}": _strip_asterisks(str(s[key]))
                for key in WAREHOUSE_CONFIG_KEYS
                if s.get(key) not in (None, "")
            },
            "secrets_bigquery_project_id": _strip_asterisks(s.get("bigquery_project_id", "")),
            "secrets_bigquery_region": _strip_asterisks(s.get("bigquery_region", "")),
            "secrets_data_platform_sa_file": _strip_asterisks(s.get("data_platform_sa_file", "")),
            "secrets_data_analysis_sa_file": _strip_asterisks(s.get("data_analysis_sa_file", "")),
        })

    # ---- infrastructure services --------------------------------------
    if "infrastructure_services" in config_data:
        is_ = config_data["infrastructure_services"]
        transformed.update({
            "infra_external_ip": _strip_asterisks(is_.get("external_ip", ""))
            if is_.get("external_ip") else "",
            "infra_whitelisted_ips": is_.get("whitelisted_environment_ips", "")
            if isinstance(is_.get("whitelisted_environment_ips", ""), list)
            else _strip_asterisks(is_.get("whitelisted_environment_ips", "")),
            "infra_external_dns_domain_filters": _strip_asterisks(
                is_.get("external_dns_domain_filters", "")),
        })

    # ---- data services ------------------------------------------------
    if "data_services" in config_data:
        d = config_data["data_services"]
        transformed.update({
            "data_git_provider": d.get("git_provider", ""),
            "data_git_runner_token": _strip_asterisks(d.get("git_runner_access_token", "")),
            "data_replication_destination_type": d.get("data_replication_default_destination_type", ""),
            "data_bi_system": d.get("bi_system", ""),
            "data_governance_vault_secrets": d.get("vault_secrets", ""),
        })
        finops = d.get("finops") or {}
        for key in FINOPS_CONFIG_KEYS:
            if key in finops:
                transformed[f"finops_{key}"] = finops[key]

    # ---- finalization -------------------------------------------------
    if "finalization" in config_data:
        f = config_data["finalization"]
        transformed.update({
            "finalization_git_provider": f.get("git_provider", ""),
            "finalization_git_access_token": f.get("git_access_token", ""),
            "finalization_git_repo_url": _strip_asterisks(f.get("git_repo_url", "")),
        })

    # ---- deployment options ------------------------------------------
    if "deployment" in config_data:
        dp = config_data["deployment"]
        transformed.update({
            "phases_to_run": dp.get("phases_to_run", "all"),
            "interactive": dp.get("interactive", False),
            "skip_confirmations": dp.get("skip_confirmations", True),
            "state_file": dp.get("state_file", "cli/state/deployment_state.json"),
        })

    return transformed

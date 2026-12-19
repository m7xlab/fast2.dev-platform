import os
import json
import re
import yaml
import click
import subprocess
import sys
import base64
from pathlib import Path
from contextlib import nullcontext
from datetime import datetime
import questionary
# packages including questionary). See _init_questionary() below.


# Set required environment variables for CLI usage
import platform
os.environ.setdefault('SECRET_KEY', 'cli-secret-key-for-deployment')
os.environ.setdefault('MAIL_SERVER', 'mail.smtp2go.com')
os.environ.setdefault('MAIL_PORT', '2525')
os.environ.setdefault('MAIL_USERNAME', 'cli-user')
os.environ.setdefault('MAIL_PASSWORD', 'cli-password')
os.environ.setdefault('MAIL_DEFAULT_SENDER', 'no-reply@fast2.dev')
os.environ.setdefault('DB_HOST', 'localhost')
os.environ.setdefault('DB_PORT', '5432')
os.environ.setdefault('DB_USER', 'cli-user')
os.environ.setdefault('DB_PASSWORD', 'cli-password')
os.environ.setdefault('DB_NAME', 'cli-db')
os.environ.setdefault('GOOGLE_CLIENT_ID', 'cli-client-id')
os.environ.setdefault('GOOGLE_CLIENT_SECRET', 'cli-client-secret')
os.environ.setdefault('GOOGLE_REDIRECT_URI', 'http://localhost:8080/callback')
os.environ.setdefault('GITLAB_ADMIN_ACCESS_TOKEN', 'cli-token')

# Configure Terragrunt cache location to prevent long path issues on startup.
# Implementation lives in cli.logging; this calls it on import so the
# TG_DOWNLOAD_DIR env var is set before any deploy code runs.
from cli.logging import configure_terragrunt_cache  # noqa: E402,F401
configure_terragrunt_cache()

# Import the Deployer class'es directly
from deployers.clouds.google_cloud import GoogleCloudManager
from deployers.clouds.aws_cloud import AmazonCloudManager
from utils.customer_secret_manager_operations import CustomerSecretManager
from cli.state import (
    cleanup as cleanup_customer_secrets,
    mark_phase_used,
    vault_structure_path,
)

# Configure questionary to allow pasting
questionary.Style.from_dict({
    'qmark': 'fg:yellow bold',
    'question': 'bold',
    'answer': 'fg:green bold',
    'input': 'fg:cyan',
    'pointer': 'fg:yellow bold',
    'highlighted': 'fg:blue bold',
    'selected': 'fg:cyan',
    'separator': '',
    'instruction': '',
    'text': '',
    'disabled': 'fg:gray italic'
})

# Wizard helpers (validate_customer_name_strict, questionary_validate_customer_name,
# safe_input, safe_select, safe_input_long_credential, validate_and_normalize_repo_url,
# collect_basic_config) have moved to cli.wizard. Re-export them here so the rest
# of the CLI body can keep using them unqualified.
from cli.wizard import (  # noqa: E402,F401
    validate_customer_name_strict,
    questionary_validate_customer_name,
    safe_input,
    safe_select,
    safe_input_long_credential,
    validate_and_normalize_repo_url,
    collect_basic_config,
    collect_platform_environment,
    collect_dns_config,
    collect_cert_manager_config,
    set_non_interactive,
    is_non_interactive,
    MissingAnswer,
)
from cli.dns_check import nameservers_match, public_nameservers  # noqa: E402

# Re-exported from cli.state — keep the name in this module's namespace so
# the rest of the CLI body can keep using `DeploymentState` unqualified.
# See cli.state for the full implementation.
from cli.state import DeploymentState  # noqa: E402,F401

# Re-exported from cli.config — see there for the full implementation.
from cli.config import load_config_from_file  # noqa: E402,F401
from cli.exit_codes import RC_DEPLOY_FAILED, RC_NEEDS_USER_INPUT  # noqa: E402
from cli.generate_only import (  # noqa: E402
    DEFAULT_STATE_FILE as GENERATE_ONLY_STATE_FILE,
    DEPLOY_STATE_FILE,
    PLACEHOLDER_KUBECONFIG,
    files_written_since,
    generate_only_environment,
    generated_repositories,
    group_files,
    placeholder_sa_json,
)
from utils.environment_profiles import resolve_environment  # noqa: E402
from cli.service_gates import blocked_by, run_gate  # noqa: E402
from utils.readiness import GateError  # noqa: E402
import time  # noqa: E402

# Created by the argo_workflows chart extraObjects (fast2dev-cicd-submitter SA).
ARGO_SUBMITTER_TOKEN_SECRET = "fast2dev-cicd-submitter.service-account-token"

UPGRADE = False



def needs_phase6_restore(state, base=Path(".")):
    cloud_dir = {"gcp": "google_cloud", "aws": "aws_cloud"}.get(state.config.get("cloud_provider", ""))
    return bool(state.deployment_finalized and cloud_dir
                and not (base / f"terraform/{cloud_dir}/terragrunt/bi-platform/root.hcl").exists())

def set_upgrade(enabled: bool = True) -> None:
    """Phases 4 and 5 deploy every service again, including the ones already on the cluster."""
    global UPGRADE
    UPGRADE = enabled


ONLY_SERVICES: set[str] | None = None


def service_short_name(service_file: str) -> str:
    """``5.0_data_orchestration`` -> ``data_orchestration``."""
    return re.sub(r"^\d+(\.\d+)?_", "", service_file)


def known_services() -> dict[str, str]:
    """Short name -> service file, for every infrastructure and data service."""
    out: dict[str, str] = {}
    for name, section in (("infrastructure_services_config.json", "infrastructure_services"),
                          ("data_services_config.json", "data_services")):
        with open(Path(__file__).parent / "config" / name) as f:
            for service_file in json.load(f).get(section, {}):
                out[service_short_name(service_file)] = service_file
    return out


def set_only_services(names: str | None) -> None:
    """Limit phases 4 and 5 to these services (comma-separated short names or service files)."""
    global ONLY_SERVICES
    if not names:
        ONLY_SERVICES = None
        return
    known = known_services()
    wanted = {service_short_name(n.strip()) for n in names.split(",") if n.strip()}
    unknown = sorted(wanted - set(known))
    if unknown:
        raise click.BadParameter(
            f"unknown service(s): {', '.join(unknown)}. Known: {', '.join(sorted(known))}",
            param_hint="--services",
        )
    ONLY_SERVICES = wanted


def service_selected(service_file: str) -> bool:
    return ONLY_SERVICES is None or service_short_name(service_file) in ONLY_SERVICES


class DeploymentManager:
    """Main class to manage the entire deployment process"""
    def __init__(self, state: DeploymentState, config_file: str = None, non_interactive: bool = False, logger = None, dry_run: bool = False, use_simple_input: bool = False):
        self.state = state
        self.secret_manager = None
        self.deployment_session_id = None
        self.realm_info = None
        self.config_file = config_file
        self.non_interactive = non_interactive
        self.logger = logger
        self.dry_run = dry_run
        if non_interactive:
            set_non_interactive(True)
        # Whether the wizard helpers should fall back to safe_input/safe_select
        # (better for pasting) instead of the questionary TUI prompts.
        self.use_simple_input = use_simple_input
        
        # Load configuration from file if provided
        if config_file:
            config_data = load_config_from_file(config_file)
            self.state.config.update(config_data)
            self.state.save_state()
    
    def _generate_only_service_accounts(self, secrets_config: dict) -> bool:
        """Read the BigQuery service account files, or use a placeholder in generate-only."""
        placeholder = base64.b64encode(placeholder_sa_json().encode()).decode()
        keys = (
            ('data_platform_sa_json', "data platform"),
            ('data_analysis_sa_json', "data analysis"),
        )
        for key, label in keys:
            path = ""
            while not self.non_interactive:
                path = (safe_input(f"Path to the GCP service account JSON for {label} (empty = placeholder)") or "").strip()
                if not path or Path(path).is_file():
                    break
                click.echo(f"❌ File not found: {path}")
            if path:
                try:
                    secrets_config[key] = base64.b64encode(Path(path).read_text().encode()).decode()
                except OSError as exc:
                    click.echo(f"❌ Error reading service account file: {exc}")
                    return False
            else:
                secrets_config[key] = placeholder
                click.echo(f"[GENERATE-ONLY] Placeholder service account used for {label}; replace it before deploying")
            self.state.config[f"secrets_{key}"] = secrets_config[key]
        return True

    def log_and_echo(self, message, level="info"):
        """Helper method to log and echo messages"""
        body = message.lstrip("\n")
        if self.dry_run and not body.startswith("[GENERATE-ONLY]"):
            display_message = message[:len(message) - len(body)] + f"[GENERATE-ONLY] {body}"
        else:
            display_message = message
            
        click.echo(display_message)
        if self.logger:
            if level == "info":
                self.logger.info(display_message)
            elif level == "error":
                self.logger.error(display_message)
            elif level == "warning":
                self.logger.warning(display_message)
            elif level == "debug":
                self.logger.debug(display_message)

    def phase_1_infrastructure(self) -> bool:
        """Phase 1: Infrastructure Deployment"""
        self.log_and_echo("\n🚀 PHASE 1: Infrastructure Deployment")
        
        if self.state.infrastructure_deployed:
            self.log_and_echo("✅ Infrastructure already deployed")
            return True

        # In non-interactive mode, automatically choose new infrastructure deployment
        if self.non_interactive:
            infrastructure_choice = "Deploy new infrastructure"
            click.echo(f"🤖 Non-interactive mode: {infrastructure_choice}")
        else:
            # Ask user what type of infrastructure they want to use
            infrastructure_choice = safe_select(
                "Choose infrastructure deployment option:",
                [
                    "Deploy new infrastructure",
                    "Use existing infrastructure (provide kubeconfig)"
                ]
            )
        
        if infrastructure_choice == "Deploy new infrastructure":
            return self._deploy_new_infrastructure()
        else:
            return self._use_existing_infrastructure()

    def _deploy_new_infrastructure(self) -> bool:
        """Deploy new cloud infrastructure"""
        click.echo("🚀 Deploying new cloud infrastructure...")
        
        # Use the cloud provider from the state (already collected in basic config)
        cloud_provider = self.state.config['cloud_provider']
        click.echo(f"🔧 Using cloud provider: {cloud_provider}")
        
        if cloud_provider == 'gcp':
            return self._deploy_gcp_infrastructure()
        elif cloud_provider == 'aws':
            return self._deploy_aws_infrastructure()
        elif cloud_provider == 'azure':
            click.echo("❌ Azure deployment not implemented yet")
            return False
        elif cloud_provider == 'self-managed':
            return self._deploy_onprem_infrastructure()
        else:
            click.echo(f"❌ Unsupported cloud provider: {cloud_provider}")
            return False

    def _deploy_gcp_infrastructure(self) -> bool:
        """Deploy GCP infrastructure using the GoogleCloudManager class directly"""
        click.echo("🔧 Deploying GCP infrastructure...")
        
        # Collect GCP-specific parameters (only ask for what's not already in state)
        gcp_config = self._collect_gcp_parameters()
        
        # Show deployment configuration
        click.echo("\n📋 GCP Deployment Configuration:")
        click.echo(f"  Deployment Type: {gcp_config['deployment']}")
        click.echo(f"  Customer: {self.state.config['customer']}")
        click.echo(f"  Project ID: {gcp_config['project_id']}")
        click.echo(f"  Region: {self.state.config['project_region']}")
        click.echo(f"  Domain: {self.state.config['domain_name']}")
        click.echo(f"  Admin Email: {self.state.config['user_email']}")
        click.echo(f"  Billing Account ID: {gcp_config['billing_account_id']}")
        click.echo(f"  Parent Folder: {gcp_config['parent_folder']}")
        # Display whitelisted IPs properly (handle both lists and strings)
        if isinstance(gcp_config['whitelisted_ips'], list):
            click.echo(f"  Whitelisted IPs: {', '.join(gcp_config['whitelisted_ips'])}")
        else:
            click.echo(f"  Whitelisted IPs: {gcp_config['whitelisted_ips']}")
        click.echo(f"  Terraform State: {gcp_config.get('terraform_state', 'local')}")
        if gcp_config.get('terraform_state') == 'remote':
            click.echo(f"  State Project: {gcp_config.get('state_project')}")
            click.echo(f"  State Location: {gcp_config.get('state_location')}")
            click.echo(f"  State Bucket: {gcp_config.get('state_bucket')}")
        click.echo(f"  GKE Deployment Type: {gcp_config.get('gke_deployment_type', 'zonal')}")
        
        # Show advanced parameters if they exist
        if gcp_config.get('cidr_block'):
            click.echo(f"  CIDR Block: {gcp_config['cidr_block']}")
        if gcp_config.get('cluster_ipv4_cidr_block'):
            click.echo(f"  Cluster IPv4 CIDR: {gcp_config['cluster_ipv4_cidr_block']}")
        if gcp_config.get('services_ipv4_cidr_block'):
            click.echo(f"  Services IPv4 CIDR: {gcp_config['services_ipv4_cidr_block']}")
        if gcp_config.get('private_service_connect_cidr'):
            click.echo(f"  Private Service Connect CIDR: {gcp_config['private_service_connect_cidr']}")
        if gcp_config.get('lb_subnet_cidr'):
            click.echo(f"  Load Balancer Subnet CIDR: {gcp_config['lb_subnet_cidr']}")
        if gcp_config.get('kubernetes_version'):
            click.echo(f"  Kubernetes Version: {gcp_config['kubernetes_version']}")
        if gcp_config.get('gke_machine_type'):
            click.echo(f"  GKE Machine Type: {gcp_config['gke_machine_type']}")
        if gcp_config.get('gke_spot'):
            click.echo(f"  GKE Spot Instances: {gcp_config['gke_spot']}")
        if gcp_config.get('k8s_master_ipv4_cidr_block'):
            click.echo(f"  K8s Master IPv4 CIDR: {gcp_config['k8s_master_ipv4_cidr_block']}")
        if gcp_config.get('shared_host'):
            click.echo(f"  Shared Host: {gcp_config['shared_host']}")
        
        # Confirm execution
        if self.non_interactive:
            click.echo("🤖 Non-interactive mode: Proceeding with GCP infrastructure deployment")
        else:
            if safe_select("Proceed with GCP infrastructure deployment?", ['Yes', 'No']) == 'No':
                click.echo("❌ Infrastructure deployment cancelled")
                return False
        
        try:
            # Create a simple metadata collector for CLI usage
            class SimpleMetadataCollector:
                def __init__(self):
                    self.deployment_records = []
                
                def add_deployment_record(self, record):
                    click.echo(f"📝 Deployment record: {record}")
            
            # Create GoogleCloudManager instance directly
            gcp_manager = GoogleCloudManager(
                deployment=gcp_config['deployment'],
                billing_account_id=gcp_config['billing_account_id'],
                parent_folder=gcp_config['parent_folder'],
                customer=self.state.config['customer'],
                domain_name=self.state.config['domain_name'],
                admin_email=self.state.config['user_email'],
                whitelisted_ips=gcp_config['whitelisted_ips'],
                region=self.state.config['project_region'],
                project_id=gcp_config['project_id'],
                cloud_provider='gcp',
                cidr_block=gcp_config.get('cidr_block'),
                cluster_ipv4_cidr_block=gcp_config.get('cluster_ipv4_cidr_block'),
                services_ipv4_cidr_block=gcp_config.get('services_ipv4_cidr_block'),
                private_service_connect_cidr=gcp_config.get('private_service_connect_cidr'),
                lb_subnet_cidr=gcp_config.get('lb_subnet_cidr'),
                shared_host=gcp_config.get('shared_host'),
                kubernetes_version=gcp_config.get('kubernetes_version'),
                gke_machine_type=gcp_config.get('gke_machine_type'),
                gke_spot=gcp_config.get('gke_spot'),
                k8s_master_ipv4_cidr_block=gcp_config.get('k8s_master_ipv4_cidr_block'),
                terraform_state=gcp_config.get('terraform_state'),
                state_project=gcp_config.get('state_project'),
                state_location=gcp_config.get('state_location'),
                state_bucket=gcp_config.get('state_bucket'),
                gke_deployment_type=gcp_config.get('gke_deployment_type'),
                service_account_key=None,
                access_token=None,
                refresh_token=None,
                token_expiry=None,
                token_key=None,
                metadata_collector=SimpleMetadataCollector(),
                logger=self.logger,
                dry_run=self.dry_run
            )
            
            # Execute the deployment
            self.log_and_echo("🚀 Starting GCP infrastructure deployment...")
            result = gcp_manager.run()
            
            if "successfully" in result.lower():
                self.log_and_echo("✅ GCP infrastructure deployed successfully")
                if not self.dry_run:
                    from cli.gcp_quota import cpu_quota_shortfall, quota_message, read_cpu_limits
                    try:
                        shortfall = cpu_quota_shortfall(read_cpu_limits(gcp_config['project_id'], self.state.config['project_region']))
                    except Exception as e:
                        self.logger.warning(f"Could not read the CPU quota: {e}")
                        shortfall = {}
                    if shortfall:
                        self.log_and_echo(quota_message(gcp_config.get('project_id'), shortfall), "error")
                        return False
                
                if self.dry_run:
                    self.state.kubeconfig_path = str(PLACEHOLDER_KUBECONFIG)
                else:
                    self.state.kubeconfig_path = "terraform/google_cloud/terragrunt/bi-platform/17-kubeconfig/kubeconfig"
                self.state.infrastructure_deployed = True
                self.state.save_state()
                return True
            else:
                self.log_and_echo(f"❌ GCP infrastructure deployment failed: {result}", "error")
                return False
                
        except Exception as e:
            self.log_and_echo(f"❌ Error during GCP deployment: {str(e)}", "error")
            return False

    def _collect_gcp_parameters(self) -> dict:
        """Collect GCP-specific deployment parameters (only what's not in state)"""
        gcp_config = {}
        
        click.echo("\n📋 GCP Infrastructure Configuration")
        
        # Only ask for parameters that are not already in state
        if 'gcp_deployment_type' not in self.state.config:
            gcp_config['deployment'] = safe_select(
                "Select deployment type:",
                ['basic', 'advanced']
            )
            self.state.config['gcp_deployment_type'] = gcp_config['deployment']
        else:
            gcp_config['deployment'] = self.state.config['gcp_deployment_type']
        
        if 'gcp_billing_account_id' not in self.state.config:
            gcp_config['billing_account_id'] = safe_input(
                "Enter GCP billing account ID",
                validate=lambda text: len(text) > 0
            )
            self.state.config['gcp_billing_account_id'] = gcp_config['billing_account_id']
        else:
            gcp_config['billing_account_id'] = self.state.config['gcp_billing_account_id']
        
        if 'gcp_parent_folder' not in self.state.config:
            gcp_config['parent_folder'] = safe_input(
                "Enter GCP parent folder ID",
                validate=lambda text: len(text) > 0
            )
            self.state.config['gcp_parent_folder'] = gcp_config['parent_folder']
        else:
            gcp_config['parent_folder'] = self.state.config['gcp_parent_folder']
        
        if 'gcp_whitelisted_ips' not in self.state.config:
            whitelisted_ips_input = safe_input(
                "Enter whitelisted IP addresses (comma-separated, no quotes): 192.168.1.1/32,10.0.0.1/32",
                validate=lambda text: len(text) > 0
            )
            # Parse comma-separated IPs into a list (strict format, no quotes)
            whitelisted_ips_list = [ip.strip() for ip in whitelisted_ips_input.split(',') if ip.strip()]
            gcp_config['whitelisted_ips'] = whitelisted_ips_list
            self.state.config['gcp_whitelisted_ips'] = whitelisted_ips_list
        else:
            # Handle existing configuration - ensure it's a list
            existing_ips = self.state.config['gcp_whitelisted_ips']
            if isinstance(existing_ips, str):
                # Parse comma-separated string into list (strict format, no quotes)
                gcp_config['whitelisted_ips'] = [ip.strip() for ip in existing_ips.split(',') if ip.strip()]
            else:
                gcp_config['whitelisted_ips'] = existing_ips
        
        # Project ID configuration - allow custom override
        if 'gcp_project_id' not in self.state.config or not self.state.config.get('gcp_project_id'):
            click.echo("\n🏗️ GCP Project ID Configuration")
            click.echo(f"Default project ID would be: fast2dev-{self.state.config['customer']}")
            
            default_project_id = f"fast2dev-{self.state.config['customer']}"
            if self.non_interactive:
                custom_project_id = default_project_id
            else:
                custom_project_id = safe_input(
                    "Enter GCP project ID (or press Enter to use default)",
                    default=default_project_id
                )
            gcp_config['project_id'] = custom_project_id
            self.state.config['gcp_project_id'] = gcp_config['project_id']
        else:
            gcp_config['project_id'] = self.state.config['gcp_project_id']
            click.echo(f"\n🏗️ GCP Project ID: Using existing configuration ({gcp_config['project_id']})")
        
        # State management configuration
        if 'gcp_terraform_state' not in self.state.config or not self.state.config.get('gcp_terraform_state'):
            click.echo("\n🏗️ State Management Configuration")
            click.echo("Choose the state backend type:")
            click.echo("  • LOCAL: Infrastructure files saved locally (no Fast2.Dev dependencies)")
            click.echo("  • REMOTE: Infrastructure files saved in GCS bucket (team collaboration)")
            
            gcp_config['terraform_state'] = safe_select(
                "Select Terraform state backend type:",
                ['local', 'remote']
            )
            self.state.config['gcp_terraform_state'] = gcp_config['terraform_state']
        else:
            gcp_config['terraform_state'] = self.state.config['gcp_terraform_state']
            click.echo(f"\n🏗️ State Management: Using existing configuration ({gcp_config['terraform_state']})")
        
        # Remote state configuration (only if remote is selected)
        if gcp_config['terraform_state'] == 'remote':
            if 'gcp_state_project' not in self.state.config:
                gcp_config['state_project'] = safe_input(
                    "Enter GCP project ID for remote state bucket:",
                    validate=lambda text: len(text) > 0
                )
                self.state.config['gcp_state_project'] = gcp_config['state_project']
            else:
                gcp_config['state_project'] = self.state.config['gcp_state_project']
            
            if 'gcp_state_location' not in self.state.config:
                gcp_config['state_location'] = safe_input(
                    "Enter GCS bucket location for remote state:",
                    validate=lambda text: len(text) > 0
                )
                self.state.config['gcp_state_location'] = gcp_config['state_location']
            else:
                gcp_config['state_location'] = self.state.config['gcp_state_location']
            
            if 'gcp_state_bucket' not in self.state.config:
                gcp_config['state_bucket'] = safe_input(
                    "Enter GCS bucket name for remote state:",
                    validate=lambda text: len(text) > 0
                )
                self.state.config['gcp_state_bucket'] = gcp_config['state_bucket']
            else:
                gcp_config['state_bucket'] = self.state.config['gcp_state_bucket']
            
            # Validate that all remote state parameters are provided
            if not gcp_config['state_project'] or not gcp_config['state_location'] or not gcp_config['state_bucket']:
                click.echo("❌ Error: All remote state parameters (state_project, state_location, state_bucket) are required when terraform_state=remote")
                return {}
        else:
            # For local state, set default values
            gcp_config['state_project'] = None
            gcp_config['state_location'] = None
            gcp_config['state_bucket'] = None
        
        # GKE deployment type
        if 'gcp_gke_deployment_type' not in self.state.config or not self.state.config.get('gcp_gke_deployment_type'):
            click.echo("\n🌐 GKE Deployment Type Configuration")
            click.echo("Choose the GKE deployment type:")
            click.echo("  • ZONAL: Single zone (cheaper, faster, good for demos/dev)")
            click.echo("  • MULTIZONE: Multi-zone (production-ready, better with spot instances)")
            
            gcp_config['gke_deployment_type'] = safe_select(
                "Select GKE deployment type:",
                ['zonal', 'multizone']
            )
            self.state.config['gcp_gke_deployment_type'] = gcp_config['gke_deployment_type']
        else:
            gcp_config['gke_deployment_type'] = self.state.config['gcp_gke_deployment_type']
            click.echo(f"\n🌐 GKE Deployment Type: Using existing configuration ({gcp_config['gke_deployment_type']})")
        
        # Inform about local state implications
        if gcp_config['terraform_state'] == 'local':
            click.echo("\n💾 Local State Configuration:")
            click.echo("   • Infrastructure files will be saved locally")
            click.echo("   • No dependencies on Fast2.Dev resources")
            click.echo("   • IMPORTANT: Keep infrastructure files safe!")
            click.echo("   • 'terraform destroy --all' may not work later")
            click.echo("   • Infrastructure updates will require manual reconfiguration")
            
            if safe_select("Continue with local state configuration?", ['Yes', 'No']) == 'No':
                return {}
        
        # Inform about GKE deployment type implications
        if gcp_config['gke_deployment_type'] == 'zonal':
            click.echo("\n🌐 Zonal GKE Configuration:")
            click.echo("   • Single zone deployment (cheaper/faster)")
            click.echo("   • Good for demos, development, and testing")
            click.echo("   • Lower cost (no master node charges)")
            click.echo("   • Faster deployment and teardown")
        elif gcp_config['gke_deployment_type'] == 'multizone':
            click.echo("\n🌐 Multizone GKE Configuration:")
            click.echo("   • Multi-zone deployment (production-ready)")
            click.echo("   • Better for production environments")
            click.echo("   • Scales better with spot instances")
            click.echo("   • Higher availability and stability")
            click.echo("   • Higher cost (master node charges apply)")
        
        # Optional advanced parameters (only for advanced deployment)
        if gcp_config['deployment'] == 'advanced':
            click.echo("\n🔧 Advanced Configuration")
            
            # CIDR blocks
            if 'gcp_cidr_block' not in self.state.config:
                if safe_select("Would you like to configure custom CIDR blocks?", ['Yes', 'No'], default='No') == 'Yes':
                    gcp_config['cidr_block'] = safe_input(
                        "Enter CIDR block for VPC",
                        default="10.0.0.0/16"
                    )
                    self.state.config['gcp_cidr_block'] = gcp_config['cidr_block']
            else:
                gcp_config['cidr_block'] = self.state.config['gcp_cidr_block']
            
            if 'gcp_cluster_ipv4_cidr_block' not in self.state.config:
                if safe_select("Would you like to configure cluster IPv4 CIDR block?", ['Yes', 'No'], default='No') == 'Yes':
                    gcp_config['cluster_ipv4_cidr_block'] = safe_input(
                        "Enter cluster IPv4 CIDR block",
                        default="10.1.0.0/16"
                    )
                    self.state.config['gcp_cluster_ipv4_cidr_block'] = gcp_config['cluster_ipv4_cidr_block']
            else:
                gcp_config['cluster_ipv4_cidr_block'] = self.state.config['gcp_cluster_ipv4_cidr_block']
            
            if 'gcp_services_ipv4_cidr_block' not in self.state.config:
                if safe_select("Would you like to configure services IPv4 CIDR block?", ['Yes', 'No'], default='No') == 'Yes':
                    gcp_config['services_ipv4_cidr_block'] = safe_input(
                        "Enter services IPv4 CIDR block",
                        default="10.2.0.0/16"
                    )
                    self.state.config['gcp_services_ipv4_cidr_block'] = gcp_config['services_ipv4_cidr_block']
            else:
                gcp_config['services_ipv4_cidr_block'] = self.state.config['gcp_services_ipv4_cidr_block']
            
            if 'gcp_private_service_connect_cidr' not in self.state.config:
                if safe_select("Would you like to configure private service connect CIDR?", ['Yes', 'No'], default='No') == 'Yes':
                    gcp_config['private_service_connect_cidr'] = safe_input(
                        "Enter private service connect CIDR",
                        default="10.3.0.0/16"
                    )
                    self.state.config['gcp_private_service_connect_cidr'] = gcp_config['private_service_connect_cidr']
            else:
                gcp_config['private_service_connect_cidr'] = self.state.config['gcp_private_service_connect_cidr']
            
            if 'gcp_lb_subnet_cidr' not in self.state.config:
                if safe_select("Would you like to configure load balancer subnet CIDR?", ['Yes', 'No'], default='No') == 'Yes':
                    gcp_config['lb_subnet_cidr'] = safe_input(
                        "Enter load balancer subnet CIDR",
                        default="10.4.0.0/16"
                    )
                    self.state.config['gcp_lb_subnet_cidr'] = gcp_config['lb_subnet_cidr']
            else:
                gcp_config['lb_subnet_cidr'] = self.state.config['gcp_lb_subnet_cidr']
            
            # Kubernetes configuration
            if 'gcp_kubernetes_version' not in self.state.config:
                if safe_select("Would you like to configure Kubernetes version?", ['Yes', 'No'], default='No') == 'Yes':
                    gcp_config['kubernetes_version'] = safe_input(
                        "Enter Kubernetes version",
                        default="1.28"
                    )
                    self.state.config['gcp_kubernetes_version'] = gcp_config['kubernetes_version']
            else:
                gcp_config['kubernetes_version'] = self.state.config['gcp_kubernetes_version']
            
            if 'gcp_gke_machine_type' not in self.state.config:
                if safe_select("Would you like to configure GKE machine type?", ['Yes', 'No'], default='No') == 'Yes':
                    gcp_config['gke_machine_type'] = safe_input(
                        "Enter GKE machine type",
                        default="e2-standard-4"
                    )
                    self.state.config['gcp_gke_machine_type'] = gcp_config['gke_machine_type']
            else:
                gcp_config['gke_machine_type'] = self.state.config['gcp_gke_machine_type']
            
            if 'gcp_gke_spot' not in self.state.config:
                if safe_select("Would you like to configure GKE spot instances?", ['Yes', 'No'], default='No') == 'Yes':
                    gcp_config['gke_spot'] = safe_select(
                        "Enable GKE spot instances?",
                        ['true', 'false']
                    )
                    self.state.config['gcp_gke_spot'] = gcp_config['gke_spot']
            else:
                gcp_config['gke_spot'] = self.state.config['gcp_gke_spot']
            
            if 'gcp_k8s_master_ipv4_cidr_block' not in self.state.config:
                if safe_select("Would you like to configure Kubernetes master IPv4 CIDR block?", ['Yes', 'No'], default='No') == 'Yes':
                    gcp_config['k8s_master_ipv4_cidr_block'] = safe_input(
                        "Enter Kubernetes master IPv4 CIDR block",
                        default="172.16.0.0/28"
                    )
                    self.state.config['gcp_k8s_master_ipv4_cidr_block'] = gcp_config['k8s_master_ipv4_cidr_block']
            else:
                gcp_config['k8s_master_ipv4_cidr_block'] = self.state.config['gcp_k8s_master_ipv4_cidr_block']
            
            # Shared host configuration
            if 'gcp_shared_host' not in self.state.config:
                if safe_select("Would you like to configure shared host?", ['Yes', 'No'], default='No') == 'Yes':
                    gcp_config['shared_host'] = safe_input(
                        "Enter shared host configuration"
                    )
                    self.state.config['gcp_shared_host'] = gcp_config['shared_host']
            else:
                gcp_config['shared_host'] = self.state.config['gcp_shared_host']
        else:
            click.echo("\n✅ Using default configuration for basic deployment")
        
        return gcp_config

    def _deploy_aws_infrastructure(self) -> bool:
        """Deploy AWS (EKS) infrastructure using the AmazonCloudManager class directly"""
        click.echo("🔧 Deploying AWS infrastructure...")

        aws_config = self._collect_aws_parameters()

        click.echo("\n📋 AWS Deployment Configuration:")
        click.echo(f"  Deployment Type: {aws_config['deployment']}")
        click.echo(f"  Customer: {self.state.config['customer']}")
        click.echo(f"  Region: {self.state.config['project_region']}")
        click.echo(f"  Domain: {self.state.config['domain_name']}")
        click.echo(f"  Admin Email: {self.state.config['user_email']}")
        click.echo(f"  Cluster Name: {aws_config['cluster_name']}")
        click.echo(f"  Kubernetes Version: {aws_config['cluster_version']}")
        click.echo(f"  Node Capacity: {aws_config['eks_capacity_type']} "
                   f"({aws_config['eks_min_size']}-{aws_config['eks_max_size']}, desired {aws_config['eks_desired_size']})")
        if isinstance(aws_config['whitelisted_ips'], list):
            click.echo(f"  Whitelisted IPs: {', '.join(aws_config['whitelisted_ips'])}")
        else:
            click.echo(f"  Whitelisted IPs: {aws_config['whitelisted_ips']}")
        click.echo(f"  Terraform State: {aws_config.get('terraform_state', 'local')}")
        click.echo(f"  Parent DNS: {aws_config['parent_dns_provider']} "
                   f"(zone: {aws_config.get('parent_dns_zone_name') or self.state.config['domain_name']})")

        if self.non_interactive:
            click.echo("🤖 Non-interactive mode: Proceeding with AWS infrastructure deployment")
        else:
            if safe_select("Proceed with AWS infrastructure deployment?", ['Yes', 'No']) == 'No':
                click.echo("❌ Infrastructure deployment cancelled")
                return False

        try:
            class SimpleMetadataCollector:
                def __init__(self):
                    self.deployment_records = []

                def add_deployment_record(self, record):
                    click.echo(f"📝 Deployment record: {record}")

            aws_manager = AmazonCloudManager(
                deployment=aws_config['deployment'],
                customer=self.state.config['customer'],
                domain_name=self.state.config['domain_name'],
                admin_email=self.state.config['user_email'],
                whitelisted_ips=aws_config['whitelisted_ips'],
                region=self.state.config['project_region'],
                cloud_provider='aws',
                cluster_name=aws_config.get('cluster_name'),
                cluster_version=aws_config.get('cluster_version'),
                eks_capacity_type=aws_config.get('eks_capacity_type'),
                eks_min_size=aws_config.get('eks_min_size'),
                eks_max_size=aws_config.get('eks_max_size'),
                eks_desired_size=aws_config.get('eks_desired_size'),
                vpc_cidr=aws_config.get('vpc_cidr'),
                parent_dns_provider=aws_config.get('parent_dns_provider'),
                parent_dns_zone_name=aws_config.get('parent_dns_zone_name'),
                parent_dns_project_id=aws_config.get('parent_dns_project_id'),
                terraform_state=aws_config.get('terraform_state'),
                state_bucket=aws_config.get('state_bucket'),
                state_region=aws_config.get('state_region'),
                state_dynamodb_table=aws_config.get('state_dynamodb_table'),
                aws_profile=aws_config.get('aws_profile'),
                aws_access_key_id=aws_config.get('aws_access_key_id'),
                aws_secret_access_key=aws_config.get('aws_secret_access_key'),
                aws_session_token=aws_config.get('aws_session_token'),
                metadata_collector=SimpleMetadataCollector(),
                logger=self.logger,
                dry_run=self.dry_run
            )

            self.log_and_echo("🚀 Starting AWS infrastructure deployment...")
            result = aws_manager.run()

            if "successfully" in result.lower():
                self.log_and_echo("✅ AWS infrastructure deployed successfully")
                if self.dry_run:
                    self.state.kubeconfig_path = str(PLACEHOLDER_KUBECONFIG)
                else:
                    self.state.kubeconfig_path = "terraform/aws_cloud/terragrunt/bi-platform/kubeconfig/kubeconfig"
                self.state.infrastructure_deployed = True
                self.state.save_state()
                return True
            else:
                self.log_and_echo(f"❌ AWS infrastructure deployment failed: {result}", "error")
                return False

        except Exception as e:
            self.log_and_echo(f"❌ Error during AWS deployment: {str(e)}", "error")
            return False

    def _collect_aws_parameters(self) -> dict:
        """Collect AWS-specific deployment parameters (only what's not in state)"""
        aws_config = {}

        click.echo("\n📋 AWS Infrastructure Configuration")

        if 'aws_deployment_type' not in self.state.config:
            aws_config['deployment'] = safe_select(
                "Select deployment type:",
                ['basic', 'advanced']
            )
            self.state.config['aws_deployment_type'] = aws_config['deployment']
        else:
            aws_config['deployment'] = self.state.config['aws_deployment_type']

        # Whitelisted IPs (shared format with GCP)
        if 'aws_whitelisted_ips' not in self.state.config:
            whitelisted_ips_input = safe_input(
                "Enter whitelisted IP addresses (comma-separated, no quotes): 192.168.1.1/32,10.0.0.1/32",
                validate=lambda text: len(text) > 0
            )
            whitelisted_ips_list = [ip.strip() for ip in whitelisted_ips_input.split(',') if ip.strip()]
            aws_config['whitelisted_ips'] = whitelisted_ips_list
            self.state.config['aws_whitelisted_ips'] = whitelisted_ips_list
        else:
            existing_ips = self.state.config['aws_whitelisted_ips']
            if isinstance(existing_ips, str):
                aws_config['whitelisted_ips'] = [ip.strip() for ip in existing_ips.split(',') if ip.strip()]
            else:
                aws_config['whitelisted_ips'] = existing_ips

        # EKS cluster
        default_cluster = f"fast2dev-{self.state.config['customer']}-eks"
        aws_config['cluster_name'] = self.state.config.get('aws_cluster_name') or (
            default_cluster if self.non_interactive else
            safe_input("Enter EKS cluster name", default=default_cluster)
        )
        self.state.config['aws_cluster_name'] = aws_config['cluster_name']

        aws_config['cluster_version'] = self.state.config.get('aws_cluster_version') or (
            "1.32" if self.non_interactive else
            safe_input("Enter Kubernetes version", default="1.32")
        )
        self.state.config['aws_cluster_version'] = aws_config['cluster_version']

        aws_config['eks_capacity_type'] = self.state.config.get('aws_eks_capacity_type') or (
            "SPOT" if self.non_interactive else
            safe_select("Select node capacity type:", ['SPOT', 'ON_DEMAND'])
        )
        self.state.config['aws_eks_capacity_type'] = aws_config['eks_capacity_type']

        aws_config['eks_min_size'] = int(self.state.config.get('aws_eks_min_size', 6))
        aws_config['eks_max_size'] = int(self.state.config.get('aws_eks_max_size', 10))
        aws_config['eks_desired_size'] = int(self.state.config.get('aws_eks_desired_size', 6))
        aws_config['vpc_cidr'] = self.state.config.get('aws_vpc_cidr', '172.22.0.0/16')

        # DNS delegation parent
        if 'aws_parent_dns_provider' not in self.state.config:
            aws_config['parent_dns_provider'] = (
                "route53" if self.non_interactive else
                safe_select(
                    "Where is the PARENT DNS zone that delegates to the platform subdomain?",
                    ['route53', 'cloudflare', 'cloud_dns', 'manual']
                )
            )
            self.state.config['aws_parent_dns_provider'] = aws_config['parent_dns_provider']
        else:
            aws_config['parent_dns_provider'] = self.state.config['aws_parent_dns_provider']

        default_parent_zone = self.state.config['domain_name']
        aws_config['parent_dns_zone_name'] = self.state.config.get('aws_parent_dns_zone_name') or (
            default_parent_zone if self.non_interactive else
            safe_input("Enter the parent DNS zone name", default=default_parent_zone)
        )
        self.state.config['aws_parent_dns_zone_name'] = aws_config['parent_dns_zone_name']
        aws_config['parent_dns_project_id'] = self.state.config.get('aws_parent_dns_project_id')

        # Terraform state backend
        aws_config['terraform_state'] = self.state.config.get('aws_terraform_state', 'local')
        aws_config['state_bucket'] = self.state.config.get('aws_state_bucket', 'fast2dev-terraform-states')
        aws_config['state_region'] = self.state.config.get('aws_state_region', self.state.config['project_region'])
        aws_config['state_dynamodb_table'] = self.state.config.get('aws_state_dynamodb_table', 'fast2dev-terraform-states')
        aws_config['aws_profile'] = self.state.config.get('aws_profile') or None
        aws_config['aws_access_key_id'] = self.state.config.get('aws_access_key_id') or None
        aws_config['aws_secret_access_key'] = self.state.config.get('aws_secret_access_key') or None
        aws_config['aws_session_token'] = self.state.config.get('aws_session_token') or None

        return aws_config

    def _deploy_onprem_infrastructure(self) -> bool:
        """Deploy on-premise infrastructure by collecting kubeconfig and storage class"""
        click.echo("🔧 Configuring on-premise infrastructure...")
        
        # Collect on-premise specific parameters
        onprem_config = self._collect_onprem_parameters()
        
        if not onprem_config:
            click.echo("❌ On-premise configuration cancelled")
            return False
        
        # Show deployment configuration
        click.echo("\n📋 On-Premise Infrastructure Configuration:")
        click.echo(f"  Customer: {self.state.config['customer']}")
        click.echo(f"  Domain: {self.state.config['domain_name']}")
        click.echo(f"  Admin Email: {self.state.config['user_email']}")
        click.echo(f"  Kubeconfig Path: {onprem_config['kubeconfig_path']}")
        click.echo(f"  Cluster Name: {onprem_config['cluster_name']}")
        click.echo(f"  Storage Class: {onprem_config['storage_class']}")
        
        # Confirm execution
        if self.non_interactive:
            click.echo("🤖 Non-interactive mode: Proceeding with on-premise infrastructure configuration")
        else:
            if safe_select("Proceed with on-premise infrastructure configuration?", ['Yes', 'No']) == 'No':
                click.echo("❌ On-premise infrastructure configuration cancelled")
                return False
        
        try:
            # Verify kubeconfig is valid
            result = subprocess.run(
                ["kubectl", "--kubeconfig", onprem_config['kubeconfig_path'], "cluster-info"],
                capture_output=True,
                text=True,
                timeout=30
            )
            
            if result.returncode == 0:
                click.echo("✅ Kubeconfig is valid and cluster is accessible")
                
                # Set kubeconfig path for next steps
                self.state.kubeconfig_path = onprem_config['kubeconfig_path']
                self.state.infrastructure_deployed = True
                self.state.save_state()
                return True
            else:
                click.echo(f"❌ Invalid kubeconfig: {result.stderr}")
                return False
                
        except subprocess.TimeoutExpired:
            click.echo("❌ Timeout connecting to cluster")
            return False
        except Exception as e:
            click.echo(f"❌ Error validating kubeconfig: {str(e)}")
            return False

    def _collect_onprem_parameters(self) -> dict:
        """Collect on-premise specific deployment parameters"""
        onprem_config = {}
        
        click.echo("\n📋 On-Premise Infrastructure Configuration")
        
        # Kubeconfig path
        if 'onprem_kubeconfig_path' not in self.state.config:
            onprem_config['kubeconfig_path'] = safe_input(
                "Enter path to kubeconfig file",
                validate=lambda path: Path(path).exists()
            )
            self.state.config['onprem_kubeconfig_path'] = onprem_config['kubeconfig_path']
        else:
            onprem_config['kubeconfig_path'] = self.state.config['onprem_kubeconfig_path']
        
        # Cluster name
        if 'onprem_cluster_name' not in self.state.config:
            onprem_config['cluster_name'] = safe_input(
                "Enter cluster name",
                default=f"fast2dev-{self.state.config['customer']}-cluster"
            )
            self.state.config['onprem_cluster_name'] = onprem_config['cluster_name']
        else:
            onprem_config['cluster_name'] = self.state.config['onprem_cluster_name']
        
        # Storage class
        if 'onprem_storage_class' not in self.state.config:
            onprem_config['storage_class'] = safe_input(
                "Enter storage class name",
                default="local-storage"
            )
            self.state.config['onprem_storage_class'] = onprem_config['storage_class']
        else:
            onprem_config['storage_class'] = self.state.config['onprem_storage_class']
        
        return onprem_config

    def _collect_secrets_parameters(self) -> dict:
        """Collect parameters needed for secrets generation"""
        secrets_config = {}
        
        click.echo("\n🔐 Secrets Generation Configuration")
        
        # Data analysis platform
        if 'secrets_data_analysis_platform' not in self.state.config:
            secrets_config['data_analysis_platform'] = safe_select(
                "Select data analysis platform (none = external BI such as Looker, Power BI or ThoughtSpot):",
                list(self.BI_CHOICES)
            )
            self.state.config['secrets_data_analysis_platform'] = secrets_config['data_analysis_platform']
        else:
            secrets_config['data_analysis_platform'] = self.state.config['secrets_data_analysis_platform']
        
        # Data warehouse platform
        if 'secrets_data_warehouse_platform' not in self.state.config:
            secrets_config['data_warehouse_platform'] = safe_select(
                "Select data warehouse platform:",
                ['bigquery', 'snowflake', 'redshift', 'motherduck']
            )
            self.state.config['secrets_data_warehouse_platform'] = secrets_config['data_warehouse_platform']
        else:
            secrets_config['data_warehouse_platform'] = self.state.config['secrets_data_warehouse_platform']

        self._collect_warehouse_connection(secrets_config)
        
        # Cloud provider specific configuration
        cloud_provider = self.state.config.get('cloud_provider', 'gcp')
        
        # Project ID and cloud-specific settings
        if cloud_provider == 'gcp':
            if 'gcp_project_id' in self.state.config:
                secrets_config['project_id'] = self.state.config['gcp_project_id']
                secrets_config['bigquery_project_id'] = self.state.config['gcp_project_id']
            else:
                secrets_config['project_id'] = f"fast2dev-{self.state.config['customer']}"
                secrets_config['bigquery_project_id'] = f"fast2dev-{self.state.config['customer']}"
            
            # GCP Service account JSON files - only required if BigQuery is selected
            if secrets_config['data_warehouse_platform'] == 'bigquery':
                if 'secrets_data_platform_sa_json' not in self.state.config:
                    # For GCP infrastructure, automatically use the service account keys from infrastructure deployment
                    if self.state.config.get('cloud_provider') == 'gcp':
                        # Try to read from the expected locations from infrastructure deployment
                        data_platform_sa_path = "terraform/google_cloud/terragrunt/bi-platform/08-dbt_deploy_sa/sa_key.txt"
                        data_analysis_sa_path = "terraform/google_cloud/terragrunt/bi-platform/15-bi_data_sa/sa_key.txt"
                        
                        try:
                            with open(data_platform_sa_path, 'r') as f:
                                secrets_config['data_platform_sa_json'] = f.read().strip()
                            with open(data_analysis_sa_path, 'r') as f:
                                secrets_config['data_analysis_sa_json'] = f.read().strip()
                            
                            # Save to state
                            self.state.config['secrets_data_platform_sa_json'] = secrets_config['data_platform_sa_json']
                            self.state.config['secrets_data_analysis_sa_json'] = secrets_config['data_analysis_sa_json']
                            click.echo("✅ GCP service account keys automatically loaded from infrastructure deployment")
                            click.echo("   • Data Platform SA: 08-dbt_deploy_sa/sa_key.txt")
                            click.echo("   • Data Analysis SA: 15-bi_data_sa/sa_key.txt")
                        except FileNotFoundError:
                            if self.dry_run:
                                click.echo("⚠️ GCP service account keys not found from infrastructure deployment")
                                if not self._generate_only_service_accounts(secrets_config):
                                    return {}
                            else:
                                click.echo("⚠️ GCP service account keys not found from infrastructure deployment")
                                click.echo("Please provide paths to Google Cloud service account JSON files:")
                                
                                # Ask for file paths
                                data_platform_sa_file = safe_input(
                                    "Enter path to GCP service account JSON file for data platform:",
                                    validate=lambda x: len(x) > 0 and Path(x).exists()
                                )
                                data_analysis_sa_file = safe_input(
                                    "Enter path to GCP service account JSON file for data analysis:",
                                    validate=lambda x: len(x) > 0 and Path(x).exists()
                                )
                                
                                # Read and encode files to base64
                                try:
                                    with open(data_platform_sa_file, 'r') as f:
                                        import base64
                                        secrets_config['data_platform_sa_json'] = base64.b64encode(f.read().encode()).decode()
                                    with open(data_analysis_sa_file, 'r') as f:
                                        secrets_config['data_analysis_sa_json'] = base64.b64encode(f.read().encode()).decode()
                                    
                                    # Save to state
                                    self.state.config['secrets_data_platform_sa_json'] = secrets_config['data_platform_sa_json']
                                    self.state.config['secrets_data_analysis_sa_json'] = secrets_config['data_analysis_sa_json']
                                    click.echo("✅ GCP service account files loaded and encoded to base64")
                                except Exception as e:
                                    click.echo(f"❌ Error reading service account files: {str(e)}")
                                    return {}
                    else:
                        # For non-GCP infrastructure, ask for service account files
                        if self.dry_run:
                            click.echo("🔐 GCP Service Account Configuration (BigQuery requires GCP service account)")
                            if not self._generate_only_service_accounts(secrets_config):
                                return {}
                        else:
                            click.echo("🔐 GCP Service Account Configuration (BigQuery requires GCP service account)")
                            click.echo("Please provide paths to Google Cloud service account JSON files:")
                            
                            # Ask for file paths
                            data_platform_sa_file = safe_input(
                                "Enter path to GCP service account JSON file for data platform:",
                                validate=lambda x: len(x) > 0 and Path(x).exists()
                            )
                            data_analysis_sa_file = safe_input(
                                "Enter path to GCP service account JSON file for data analysis:",
                                validate=lambda x: len(x) > 0 and Path(x).exists()
                            )
                            
                            # Read and encode files to base64
                            try:
                                with open(data_platform_sa_file, 'r') as f:
                                    import base64
                                    secrets_config['data_platform_sa_json'] = base64.b64encode(f.read().encode()).decode()
                                with open(data_analysis_sa_file, 'r') as f:
                                    secrets_config['data_analysis_sa_json'] = base64.b64encode(f.read().encode()).decode()
                                
                                # Save to state
                                self.state.config['secrets_data_platform_sa_json'] = secrets_config['data_platform_sa_json']
                                self.state.config['secrets_data_analysis_sa_json'] = secrets_config['data_analysis_sa_json']
                                click.echo("✅ GCP service account files loaded and encoded to base64")
                            except Exception as e:
                                click.echo(f"❌ Error reading service account files: {str(e)}")
                                return {}
                else:
                    secrets_config['data_platform_sa_json'] = self.state.config['secrets_data_platform_sa_json']
                    secrets_config['data_analysis_sa_json'] = self.state.config['secrets_data_analysis_sa_json']

                # Ensure BigQuery project and region are set for GCP
                # Project ID: prefer explicit YAML value, otherwise fall back to GCP project id
                if self.state.config.get('secrets_bigquery_project_id'):
                    secrets_config['bigquery_project_id'] = self.state.config['secrets_bigquery_project_id']
                else:
                    secrets_config['bigquery_project_id'] = secrets_config.get('bigquery_project_id') or self.state.config.get('gcp_project_id') or f"fast2dev-{self.state.config['customer']}"
                    self.state.config['secrets_bigquery_project_id'] = secrets_config['bigquery_project_id']

                # Region: prefer explicit YAML value, otherwise use deployment project_region
                if self.state.config.get('secrets_bigquery_region'):
                    secrets_config['bigquery_region'] = self.state.config['secrets_bigquery_region']
                else:
                    secrets_config['bigquery_region'] = self.state.config.get('project_region', 'us-central1')
                    self.state.config['secrets_bigquery_region'] = secrets_config['bigquery_region']
            else:
                # Not BigQuery, no GCP service account needed
                click.echo("ℹ️ GCP service account not required (not using BigQuery)")
                secrets_config['data_platform_sa_json'] = ""
                secrets_config['data_analysis_sa_json'] = ""
        
        elif cloud_provider == 'aws':
            # AWS configuration
            secrets_config['project_id'] = f"fast2dev-{self.state.config['customer']}"
            secrets_config['bigquery_project_id'] = f"fast2dev-{self.state.config['customer']}"
            
            # Service account credentials - depends on data warehouse choice
            if secrets_config['data_warehouse_platform'] == 'bigquery':
                # BigQuery requires GCP service accounts and project details (even when deploying on AWS)
                if 'secrets_data_platform_sa_json' not in self.state.config:
                    click.echo("🔐 GCP Service Account Configuration (BigQuery requires GCP service account)")
                    click.echo("Please provide paths to Google Cloud service account JSON files:")
                    
                    # Ask for file paths
                    data_platform_sa_file = safe_input(
                        "Enter path to GCP service account JSON file for data platform:",
                        validate=lambda x: len(x) > 0 and Path(x).exists()
                    )
                    data_analysis_sa_file = safe_input(
                        "Enter path to GCP service account JSON file for data analysis:",
                        validate=lambda x: len(x) > 0 and Path(x).exists()
                    )
                    
                    # Read and encode files to base64
                    try:
                        with open(data_platform_sa_file, 'r') as f:
                            import base64
                            secrets_config['data_platform_sa_json'] = base64.b64encode(f.read().encode()).decode()
                        with open(data_analysis_sa_file, 'r') as f:
                            secrets_config['data_analysis_sa_json'] = base64.b64encode(f.read().encode()).decode()
                        
                        # Save to state
                        self.state.config['secrets_data_platform_sa_json'] = secrets_config['data_platform_sa_json']
                        self.state.config['secrets_data_analysis_sa_json'] = secrets_config['data_analysis_sa_json']
                        click.echo("✅ GCP service account files loaded and encoded to base64")
                    except Exception as e:
                        click.echo(f"❌ Error reading service account files: {str(e)}")
                        return {}
                
                # Collect BigQuery-specific parameters
                click.echo("🔧 BigQuery Configuration (required for BigQuery data warehouse)")
                
                # BigQuery Project ID
                if 'secrets_bigquery_project_id' not in self.state.config:
                    bigquery_project_id = safe_input(
                        "Enter BigQuery project ID:",
                        default=f"fast2dev-{self.state.config['customer']}"
                    )
                    secrets_config['bigquery_project_id'] = bigquery_project_id
                    self.state.config['secrets_bigquery_project_id'] = bigquery_project_id
                else:
                    secrets_config['bigquery_project_id'] = self.state.config['secrets_bigquery_project_id']
                
                # BigQuery Region
                if 'secrets_bigquery_region' not in self.state.config:
                    bigquery_region = safe_input(
                        "Enter BigQuery region:",
                        default="us-central1"
                    )
                    secrets_config['bigquery_region'] = bigquery_region
                    self.state.config['secrets_bigquery_region'] = bigquery_region
                else:
                    secrets_config['bigquery_region'] = self.state.config['secrets_bigquery_region']
                
                click.echo("✅ BigQuery configuration completed")
            
            elif secrets_config['data_warehouse_platform'] in ['snowflake', 'redshift']:
                # Snowflake/Redshift require AWS credentials
                if 'secrets_data_platform_sa_json' not in self.state.config:
                    click.echo(f"🔐 AWS Credentials Configuration ({secrets_config['data_warehouse_platform'].title()} requires AWS credentials)")
                    click.echo("Please provide paths to AWS credential files:")
                    
                    # Ask for file paths
                    data_platform_sa_file = safe_input(
                        "Enter path to AWS credentials file for data platform:",
                        validate=lambda x: len(x) > 0 and Path(x).exists()
                    )
                    data_analysis_sa_file = safe_input(
                        "Enter path to AWS credentials file for data analysis:",
                        validate=lambda x: len(x) > 0 and Path(x).exists()
                    )
                    
                    # Read and encode files to base64
                    try:
                        with open(data_platform_sa_file, 'r') as f:
                            import base64
                            secrets_config['data_platform_sa_json'] = base64.b64encode(f.read().encode()).decode()
                        with open(data_analysis_sa_file, 'r') as f:
                            secrets_config['data_analysis_sa_json'] = base64.b64encode(f.read().encode()).decode()
                        
                        # Save to state
                        self.state.config['secrets_data_platform_sa_json'] = secrets_config['data_platform_sa_json']
                        self.state.config['secrets_data_analysis_sa_json'] = secrets_config['data_analysis_sa_json']
                        click.echo("✅ AWS credential files loaded and encoded to base64")
                    except Exception as e:
                        click.echo(f"❌ Error reading credential files: {str(e)}")
                        return {}
                else:
                    secrets_config['data_platform_sa_json'] = self.state.config['secrets_data_platform_sa_json']
                    secrets_config['data_analysis_sa_json'] = self.state.config['secrets_data_analysis_sa_json']
            elif secrets_config['data_warehouse_platform'] == 'motherduck':
                click.echo("ℹ️ AWS credentials not required (MotherDuck uses a token)")
                secrets_config['data_platform_sa_json'] = ""
                secrets_config['data_analysis_sa_json'] = ""
            else:
                # Unknown data warehouse
                click.echo(f"⚠️ Unknown data warehouse: {secrets_config['data_warehouse_platform']}")
                secrets_config['data_platform_sa_json'] = ""
                secrets_config['data_analysis_sa_json'] = ""
        
        elif cloud_provider == 'azure':
            # Azure configuration
            secrets_config['project_id'] = f"fast2dev-{self.state.config['customer']}"
            secrets_config['bigquery_project_id'] = f"fast2dev-{self.state.config['customer']}"
            
            # Azure Service Principal credentials - only required if BigQuery is selected
            if secrets_config['data_warehouse_platform'] == 'bigquery':
                if 'secrets_data_platform_sa_json' not in self.state.config:
                    click.echo("🔐 Azure Service Principal Configuration (BigQuery requires Azure service principal)")
                    click.echo("Please provide paths to Azure service principal credential files:")
                    
                    # Ask for file paths
                    data_platform_sa_file = safe_input(
                        "Enter path to Azure service principal credentials file for data platform:",
                        validate=lambda x: len(x) > 0 and Path(x).exists()
                    )
                    data_analysis_sa_file = safe_input(
                        "Enter path to Azure service principal credentials file for data analysis:",
                        validate=lambda x: len(x) > 0 and Path(x).exists()
                    )
                    
                    # Read and encode files to base64
                    try:
                        with open(data_platform_sa_file, 'r') as f:
                            import base64
                            secrets_config['data_platform_sa_json'] = base64.b64encode(f.read().encode()).decode()
                        with open(data_analysis_sa_file, 'r') as f:
                            secrets_config['data_analysis_sa_json'] = base64.b64encode(f.read().encode()).decode()
                        
                        # Save to state
                        self.state.config['secrets_data_platform_sa_json'] = secrets_config['data_platform_sa_json']
                        self.state.config['secrets_data_analysis_sa_json'] = secrets_config['data_analysis_sa_json']
                        click.echo("✅ Azure service principal files loaded and encoded to base64")
                    except Exception as e:
                        click.echo(f"❌ Error reading service principal files: {str(e)}")
                        return {}
                else:
                    secrets_config['data_platform_sa_json'] = self.state.config['secrets_data_platform_sa_json']
                    secrets_config['data_analysis_sa_json'] = self.state.config['secrets_data_analysis_sa_json']
            else:
                # Not BigQuery, no Azure service principal needed
                click.echo("ℹ️ Azure service principal not required (not using BigQuery)")
                secrets_config['data_platform_sa_json'] = ""
                secrets_config['data_analysis_sa_json'] = ""
        
        elif cloud_provider == 'self-managed':
            # On-premise configuration
            secrets_config['project_id'] = f"fast2dev-{self.state.config['customer']}"
            secrets_config['bigquery_project_id'] = f"fast2dev-{self.state.config['customer']}"
            
            # On-premise deployments can still use BigQuery as data warehouse
            if secrets_config['data_warehouse_platform'] == 'bigquery':
                if 'secrets_data_platform_sa_json' not in self.state.config:
                    click.echo("🔐 GCP Service Account Configuration (BigQuery requires GCP service account)")
                    click.echo("Please provide paths to Google Cloud service account JSON files:")
                    
                    # Ask for file paths
                    data_platform_sa_file = safe_input(
                        "Enter path to GCP service account JSON file for data platform:",
                        validate=lambda x: len(x) > 0 and Path(x).exists()
                    )
                    data_analysis_sa_file = safe_input(
                        "Enter path to GCP service account JSON file for data analysis:",
                        validate=lambda x: len(x) > 0 and Path(x).exists()
                    )
                    
                    # Read and encode files to base64
                    try:
                        with open(data_platform_sa_file, 'r') as f:
                            import base64
                            secrets_config['data_platform_sa_json'] = base64.b64encode(f.read().encode()).decode()
                        with open(data_analysis_sa_file, 'r') as f:
                            secrets_config['data_analysis_sa_json'] = base64.b64encode(f.read().encode()).decode()
                        
                        # Save to state
                        self.state.config['secrets_data_platform_sa_json'] = secrets_config['data_platform_sa_json']
                        self.state.config['secrets_data_analysis_sa_json'] = secrets_config['data_analysis_sa_json']
                        click.echo("✅ GCP service account files loaded and encoded to base64")
                    except Exception as e:
                        click.echo(f"❌ Error reading service account files: {str(e)}")
                        return {}
                else:
                    secrets_config['data_platform_sa_json'] = self.state.config['secrets_data_platform_sa_json']
                    secrets_config['data_analysis_sa_json'] = self.state.config['secrets_data_analysis_sa_json']
                
                # Collect BigQuery-specific parameters
                click.echo("🔧 BigQuery Configuration (required for BigQuery data warehouse)")
                
                # BigQuery Project ID
                if 'secrets_bigquery_project_id' not in self.state.config:
                    bigquery_project_id = safe_input(
                        "Enter BigQuery project ID:",
                        default=f"fast2dev-{self.state.config['customer']}"
                    )
                    secrets_config['bigquery_project_id'] = bigquery_project_id
                    self.state.config['secrets_bigquery_project_id'] = bigquery_project_id
                else:
                    secrets_config['bigquery_project_id'] = self.state.config['secrets_bigquery_project_id']
                
                # BigQuery Region
                if 'secrets_bigquery_region' not in self.state.config:
                    bigquery_region = safe_input(
                        "Enter BigQuery region:",
                        default="us-central1"
                    )
                    secrets_config['bigquery_region'] = bigquery_region
                    self.state.config['secrets_bigquery_region'] = bigquery_region
                else:
                    secrets_config['bigquery_region'] = self.state.config['secrets_bigquery_region']
                
                click.echo("✅ BigQuery configuration completed")
            else:
                # Not BigQuery, no service account needed for on-premise
                click.echo("ℹ️ No cloud service account required for on-premise deployment (not using BigQuery)")
                secrets_config['data_platform_sa_json'] = ""
                secrets_config['data_analysis_sa_json'] = ""
        
        else:
            click.echo(f"⚠️ Unsupported cloud provider: {cloud_provider}")
            return {}
        
        # Git configuration
        if 'secrets_git_provider' not in self.state.config:
            secrets_config['git_provider'] = safe_select(
                "Select Git provider:",
                ['github', 'gitlab', 'gitea', 'bitbucket', 'fast2dev']
            )
            self.state.config['secrets_git_provider'] = secrets_config['git_provider']
        else:
            secrets_config['git_provider'] = self.state.config['secrets_git_provider']
        
        # Repository access method (needed before repository URL validation)
        if 'secrets_repo_access_method' not in self.state.config:
            secrets_config['repo_access_method'] = safe_select(
                "Select repository access method:",
                ['access_token', 'deploy_keys', 'ssh_keys']
            )
            self.state.config['secrets_repo_access_method'] = secrets_config['repo_access_method']
        else:
            secrets_config['repo_access_method'] = self.state.config['secrets_repo_access_method']
        
        if 'secrets_dag_repo_url' not in self.state.config:
            while True:
                try:
                    dag_repo_url = safe_input("Enter DAG repository URL:", required=True)
                    # Validate and normalize the URL based on access method
                    secrets_config['dag_repo_url'] = validate_and_normalize_repo_url(dag_repo_url, secrets_config['repo_access_method'])
                    self.state.config['secrets_dag_repo_url'] = secrets_config['dag_repo_url']
                    break
                except ValueError as e:
                    click.echo(f"❌ {e}")
                    click.echo("Please enter a valid repository URL (e.g., https://github.com/owner/repo.git or git@github.com:owner/repo.git)")
        else:
            secrets_config['dag_repo_url'] = self.state.config['secrets_dag_repo_url']
        
        if 'secrets_data_repo_url' not in self.state.config:
            while True:
                try:
                    data_repo_url = safe_input("Enter data repository URL:", required=True)
                    # Validate and normalize the URL based on access method
                    secrets_config['data_repo_url'] = validate_and_normalize_repo_url(data_repo_url, secrets_config['repo_access_method'])
                    self.state.config['secrets_data_repo_url'] = secrets_config['data_repo_url']
                    break
                except ValueError as e:
                    click.echo(f"❌ {e}")
                    click.echo("Please enter a valid repository URL (e.g., https://github.com/owner/repo.git or git@github.com:owner/repo.git)")
        else:
            secrets_config['data_repo_url'] = self.state.config['secrets_data_repo_url']
        
        if 'secrets_data_repo_main_branch' not in self.state.config:
            secrets_config['data_repo_main_branch'] = safe_input(
                "Enter data repository main branch:",
                default="main"
            )
            self.state.config['secrets_data_repo_main_branch'] = secrets_config['data_repo_main_branch']
        else:
            secrets_config['data_repo_main_branch'] = self.state.config['secrets_data_repo_main_branch']
        
        if 'secrets_git_provider_access_token' not in self.state.config:
            if safe_select("Configure Git access token?", ['Yes', 'No'], default='No') == 'Yes':
                # This is a secret — use safe_input_long_credential so
                # questionary.password (or click.prompt with hide_input)
                # is used and the value isn't echoed in the terminal.
                secrets_config['git_provider_access_token'] = safe_input_long_credential(
                    "Enter Git provider access token (input hidden):"
                )
                self.state.config['secrets_git_provider_access_token'] = secrets_config['git_provider_access_token']
        else:
            secrets_config['git_provider_access_token'] = self.state.config['secrets_git_provider_access_token']
        
        # SMTP configuration (optional)
        if 'secrets_smtp_host' not in self.state.config:
            if safe_select("Configure SMTP settings?", ['Yes', 'No'], default='No') == 'Yes':
                secrets_config['smtp_host'] = safe_input("Enter SMTP host:")
                secrets_config['smtp_port'] = safe_input("Enter SMTP port:")
                secrets_config['smtp_username'] = safe_input("Enter SMTP username:")
                secrets_config['smtp_password'] = safe_input_long_credential("Enter SMTP password:")
                
                self.state.config['secrets_smtp_host'] = secrets_config['smtp_host']
                self.state.config['secrets_smtp_port'] = secrets_config['smtp_port']
                self.state.config['secrets_smtp_username'] = secrets_config['smtp_username']
                self.state.config['secrets_smtp_password'] = secrets_config['smtp_password']
        else:
            secrets_config['smtp_host'] = self.state.config['secrets_smtp_host']
            secrets_config['smtp_port'] = self.state.config['secrets_smtp_port']
            secrets_config['smtp_username'] = self.state.config['secrets_smtp_username']
            secrets_config['smtp_password'] = self.state.config['secrets_smtp_password']
        
        # Platform administrator (first user of the platform realm)
        if not self.state.config.get('secrets_platform_admin_username'):
            secrets_config['platform_admin_username'] = safe_input(
                "Enter platform administrator username:",
                default="platform-admin",
            )
            secrets_config['platform_admin_email'] = safe_input(
                "Enter platform administrator email:",
                default=self.state.config.get('user_email', ''),
            )
            secrets_config['platform_admin_password'] = safe_input_long_credential(
                "Enter platform administrator password (input hidden, leave empty to generate one):"
            )
            self.state.config['secrets_platform_admin_username'] = secrets_config['platform_admin_username']
            self.state.config['secrets_platform_admin_email'] = secrets_config['platform_admin_email']
        else:
            secrets_config['platform_admin_username'] = self.state.config['secrets_platform_admin_username']
            secrets_config['platform_admin_email'] = self.state.config.get('secrets_platform_admin_email', '')
            secrets_config['platform_admin_password'] = self.state.config.get('secrets_platform_admin_password', '')

        # Orchestrator platform
        if 'secrets_orchestrator_platform' not in self.state.config:
            secrets_config['orchestrator_platform'] = safe_select(
                "Select orchestrator platform:",
                ['Airflow', 'Composer']
            )
            self.state.config['secrets_orchestrator_platform'] = secrets_config['orchestrator_platform']
        else:
            secrets_config['orchestrator_platform'] = self.state.config['secrets_orchestrator_platform']
        
        return secrets_config

    def _display_deploy_keys_for_repositories(self):
        """Read and display public keys for repository configuration"""
        try:
            vault_file = str(vault_structure_path(self.state.config['customer']))

            if not Path(vault_file).exists():
                click.echo("⚠️ Vault structure file not found. Deploy keys will be displayed during repository configuration.")
                return
            
            with open(vault_file, 'r') as f:
                vault_data = json.load(f)
            
            # Extract public keys
            data_platform_runner = vault_data.get('data-platform-runner', {})
            
            # Data orchestrator repository public key
            orchestrator_keys = data_platform_runner.get('ssh-keys-data-orchestrator-repo', {})
            orchestrator_public_key = orchestrator_keys.get('public', '')
            
            # Data model repository public key
            data_model_keys = data_platform_runner.get('ssh-keys-data-model-repo', {})
            data_model_public_key = data_model_keys.get('public', '')
            
            if orchestrator_public_key or data_model_public_key:
                click.echo("🔑 DEPLOY KEYS FOR REPOSITORY CONFIGURATION")
                click.echo("=" * 50)
                click.echo("Please add these public keys as deploy keys in your repositories:")
                click.echo("")
                
                if orchestrator_public_key:
                    click.echo("📁 DAG Repository Deploy Key (REQUIRED for Airflow DAG execution):")
                    click.echo(f"Repository: {self.state.config.get('secrets_dag_repo_url', 'Not configured')}")
                    click.echo("Public Key:")
                    click.echo(orchestrator_public_key)
                    click.echo("")
                
                if data_model_public_key:
                    click.echo("📁 Data Repository Deploy Key:")
                    click.echo(f"Repository: {self.state.config.get('secrets_data_repo_url', 'Not configured')}")
                    click.echo("Public Key:")
                    click.echo(data_model_public_key)
                    click.echo("")
                
                click.echo("=" * 50)
                click.echo("⚠️ CRITICAL: Deploy keys are MANDATORY for the Data Orchestrator repository")
                click.echo("The Airflow service requires SSH access to pull DAGs from the repository.")
                click.echo("Add these deploy keys to your repositories before proceeding.")
                click.echo("")
            else:
                click.echo("⚠️ No deploy keys found in vault structure. Deploy keys will be displayed during repository configuration.")
        
        except Exception as e:
            click.echo(f"⚠️ Error reading deploy keys: {str(e)}")
            click.echo("Deploy keys will be displayed during repository configuration.")

    def _fix_kubeconfig_if_needed(self) -> bool:
        """Fix kubeconfig file to use the correct gke-gcloud-auth-plugin path"""
        try:
            # Import the kubeconfig fixer
            from utils.kubeconfig_fixer import KubeconfigFixer
            
            # Get kubeconfig path from state or configuration
            kubeconfig_path = self.state.kubeconfig_path or self.state.config.get('kubeconfig_path')
            if not kubeconfig_path or not Path(kubeconfig_path).exists():
                click.echo("⚠️ Kubeconfig file not found, skipping kubeconfig fix")
                return True  # Not an error, just skip
            
            click.echo("🔧 Checking and fixing kubeconfig file...")
            
            fixer = KubeconfigFixer()
            if fixer.fix_kubeconfig(kubeconfig_path):
                click.echo("✅ Kubeconfig file fixed successfully")
                return True
            else:
                click.echo("❌ Could not fix kubeconfig file")
                return False
                
        except ImportError:
            click.echo("⚠️ Kubeconfig fixer not available, skipping kubeconfig fix")
            return True  # Not an error, just skip
        except Exception as e:
            click.echo(f"❌ Error fixing kubeconfig: {str(e)}")
            return False

    def _fix_missing_gcp_config(self):
        """Fix missing GCP configuration values with defaults"""
        try:
            # Fix terraform_state if null or missing
            if not self.state.config.get('gcp_terraform_state'):
                self.state.config['gcp_terraform_state'] = 'local'
                click.echo("🔧 Fixed missing terraform_state: set to 'local'")
            
            # Fix gke_deployment_type if null or missing
            if not self.state.config.get('gcp_gke_deployment_type'):
                self.state.config['gcp_gke_deployment_type'] = 'zonal'
                click.echo("🔧 Fixed missing gke_deployment_type: set to 'zonal'")
            
            # Save the updated configuration
            self.state.save_state()
            
        except Exception as e:
            click.echo(f"⚠️ Error fixing GCP configuration: {str(e)}")

    def _verify_deploy_keys_configured(self) -> bool:
        """Verify that deploy keys are configured in repositories"""
        click.echo("\n🔍 Verifying deploy keys configuration...")
        if self.dry_run:
            click.echo("[GENERATE-ONLY] Add the deploy keys above to your repositories before deploying")
            return True

        # For now, we'll ask the user to confirm they've added the deploy keys
        # In a real implementation, you might want to test the connection to the repositories
        confirmation = safe_select(
            "Have you added the deploy keys to your repositories?",
            ['Yes', 'No']
        )
        
        if confirmation == 'Yes':
            click.echo("✅ Deploy keys verification confirmed")
            return True
        else:
            click.echo("❌ Please add the deploy keys to your repositories first")
            return False

    def _verify_dns_nameserver_configuration(self) -> bool:
        """Surface the zone's NS records so the operator can delegate them from the domain registrar/parent zone."""
        domain_name = self.state.config.get('domain_name', '')
        customer = self.state.config.get('customer', '')
        
        if self.dry_run:
            click.echo("[GENERATE-ONLY] DNS nameserver records are checked during deployment")
            return True

        # Every deployment is isolated and owns its own DNS zone; the NS
        # records must be delegated from the domain's registrar/parent zone
        # by the operator, so always surface them.
        dns_nameservers_path = "terraform/google_cloud/terragrunt/bi-platform/05-create-dns-zone/dns_zone_nameservers.txt"
        
        if not Path(dns_nameservers_path).exists():
            click.echo("⚠️ DNS nameservers file not found. Skipping DNS verification.")
            return True
        
        # Read nameservers from file
        try:
            with open(dns_nameservers_path, 'r') as f:
                nameservers = [line.strip() for line in f.readlines() if line.strip()]
        except Exception as e:
            click.echo(f"⚠️ Error reading DNS nameservers file: {str(e)}")
            return True
        
        if not nameservers:
            click.echo("⚠️ No nameservers found in DNS file. Skipping DNS verification.")
            return True
        
        # Display DNS configuration instructions
        click.echo("\n🌐 DNS NAMESERVER CONFIGURATION REQUIRED")
        click.echo("=" * 50)
        click.echo(f"Domain: {customer}.{domain_name}")
        click.echo("")
        click.echo("IMPORTANT: You must configure DNS nameserver records for your domain.")
        click.echo("This is required for the platform to work correctly.")
        click.echo("")
        click.echo("📋 DNS Configuration Instructions:")
        click.echo("1. Log into your domain registrar's DNS management console")
        click.echo(f"2. Find the DNS settings for: {customer}.{domain_name}")
        click.echo("3. Configure the following nameserver records:")
        click.echo("")
        
        for i, nameserver in enumerate(nameservers, 1):
            click.echo(f"   NS Record {i}: {nameserver}")
        
        click.echo("")
        click.echo("4. Save the DNS configuration")
        click.echo("5. Wait for DNS propagation")
        click.echo("")
        click.echo("⚠️ NOTE: The platform will not work correctly until DNS is properly configured.")
        click.echo("")
        
        fqdn = f"{customer}.{domain_name}"
        while True:
            confirmation = safe_select(
                "Have you configured the DNS nameserver records?",
                [
                    "Yes, DNS is configured and ready",
                    "No, I need to configure DNS first",
                    "Skip DNS verification (not recommended)"
                ]
            )
            if confirmation != "Yes, DNS is configured and ready":
                break
            seen = public_nameservers(fqdn)
            if seen is None:
                click.echo("⚠️ Could not reach public DNS to verify the delegation; continuing")
                return True
            if nameservers_match(seen, nameservers):
                click.echo(f"✅ {fqdn} is delegated to the zone's nameservers (checked on public DNS)")
                return True
            click.echo(f"⚠️ Public DNS does not show the delegation for {fqdn} yet.")
            click.echo(f"   Expected: {', '.join(sorted(n.rstrip('.').lower() for n in nameservers))}")
            click.echo(f"   Found:    {', '.join(sorted(seen)) or 'no NS records'}")
            if is_non_interactive():
                click.echo("   Continuing (non-interactive); certificates and URLs fail until the delegation is live.")
                return True
            click.echo("   Check the records in the parent zone, wait a minute and answer again.")

        if confirmation == "Yes, DNS is configured and ready":
            return True
        elif confirmation == "No, I need to configure DNS first":
            click.echo("⚠️ Please configure DNS nameserver records before proceeding.")
            click.echo("   The platform requires proper DNS configuration to function correctly.")
            return False
        else:  # Skip verification
            click.echo("⚠️ Skipping DNS verification (platform may not work correctly)")
            return True

    def _data_orchestration_app_version(self) -> str:
        with open("cli/config/data_services_config.json") as f:
            services = json.load(f)["data_services"]
        return services["5.0_data_orchestration"]["app_version"]

    def _argo_cli_version(self) -> str:
        with open("cli/config/data_services_config.json") as f:
            services = json.load(f)["data_services"]
        return services["3.0_data_cicd_workflows"]["app_version"]

    def _collect_repository_parameters(self) -> dict:
        """Collect parameters needed for repository configuration"""
        repo_config = {}
        
        click.echo("\n📚 Repository Configuration")
        
        # Use existing configuration from Phase 2
        repo_config['git_provider'] = self.state.config.get('secrets_git_provider', 'fast2dev')
        repo_config['dag_repo_url'] = self.state.config.get('secrets_dag_repo_url', '')
        repo_config['data_repo_url'] = self.state.config.get('secrets_data_repo_url', '')
        repo_config['data_repo_main_branch'] = self.state.config.get('secrets_data_repo_main_branch', 'main')
        repo_config['repo_access_method'] = self.state.config.get('secrets_repo_access_method', 'deploy_keys')
        repo_config['git_provider_access_token'] = self.state.config.get('secrets_git_provider_access_token', '')
        
        # Use project ID from infrastructure
        if self.state.config.get('gcp_project_id'):
            repo_config['project_id'] = self.state.config['gcp_project_id']
            repo_config['bigquery_project_id'] = self.state.config['gcp_project_id']
        else:
            repo_config['project_id'] = f"fast2dev-{self.state.config['customer']}"
            repo_config['bigquery_project_id'] = f"fast2dev-{self.state.config['customer']}"
        
        # Use platform configurations from Phase 2
        repo_config['data_analysis_platform'] = self.state.config.get('secrets_data_analysis_platform', 'lightdash')
        repo_config['data_warehouse_platform'] = self.state.config.get('secrets_data_warehouse_platform', 'bigquery')
        repo_config['orchestrator_platform'] = self.state.config.get('secrets_orchestrator_platform', 'Airflow')
        
        # Display current configuration
        click.echo("📋 Current Repository Configuration:")
        click.echo(f"  Git Provider: {repo_config['git_provider']}")
        click.echo(f"  DAG Repository: {repo_config['dag_repo_url']}")
        click.echo(f"  Data Repository: {repo_config['data_repo_url']}")
        click.echo(f"  Data Repository Branch: {repo_config['data_repo_main_branch']}")
        click.echo(f"  Access Method: {repo_config['repo_access_method']}")
        click.echo(f"  Data Analysis Platform: {repo_config['data_analysis_platform']}")
        click.echo(f"  Data Warehouse Platform: {repo_config['data_warehouse_platform']}")
        click.echo(f"  Orchestrator Platform: {repo_config['orchestrator_platform']}")
        
        # Confirm repository configuration
        if safe_select("Proceed with repository configuration?", ['Yes', 'No']) == 'Yes':
            # User confirmed - proceed with current configuration
            return repo_config
        
        # User said No - ask if they want to modify settings or cancel
        if safe_select("Would you like to modify any repository settings?", ['Yes', 'No'], default='No') == 'No':
            click.echo("❌ Repository configuration cancelled")
            return {}
        
        # User wants to modify settings - allow modifications
        if safe_select("Modify DAG repository URL?", ['Yes', 'No'], default='No') == 'Yes':
            while True:
                try:
                    dag_repo_url = safe_input("Enter new DAG repository URL:", required=True)
                    repo_config['dag_repo_url'] = validate_and_normalize_repo_url(dag_repo_url, repo_config['repo_access_method'])
                    self.state.config['secrets_dag_repo_url'] = repo_config['dag_repo_url']
                    break
                except ValueError as e:
                    click.echo(f"❌ {e}")
                    click.echo("Please enter a valid repository URL (e.g., https://github.com/owner/repo.git or git@github.com:owner/repo.git)")
        
        if safe_select("Modify data repository URL?", ['Yes', 'No'], default='No') == 'Yes':
            while True:
                try:
                    data_repo_url = safe_input("Enter new data repository URL:", required=True)
                    repo_config['data_repo_url'] = validate_and_normalize_repo_url(data_repo_url, repo_config['repo_access_method'])
                    self.state.config['secrets_data_repo_url'] = repo_config['data_repo_url']
                    break
                except ValueError as e:
                    click.echo(f"❌ {e}")
                    click.echo("Please enter a valid repository URL (e.g., https://github.com/owner/repo.git or git@github.com:owner/repo.git)")
        
        if safe_select("Modify data repository main branch?", ['Yes', 'No'], default='No') == 'Yes':
            repo_config['data_repo_main_branch'] = safe_input("Enter new main branch:", default="main")
            self.state.config['secrets_data_repo_main_branch'] = repo_config['data_repo_main_branch']
        
        return repo_config

    def _collect_infrastructure_services_parameters(self) -> dict:
        """Collect parameters needed for infrastructure services deployment"""
        infra_config = {}
        
        click.echo("\n🔧 Infrastructure Services Configuration")
        
        # Use project ID from infrastructure
        if self.state.config.get('gcp_project_id'):
            infra_config['project_id'] = self.state.config['gcp_project_id']
        else:
            infra_config['project_id'] = f"fast2dev-{self.state.config['customer']}"
        
        # Collect missing parameters for specific services
        click.echo("📋 Collecting additional parameters for infrastructure services...")
        
        # External IP for Traefik (can be from terraform or user input)
        if 'infra_external_ip' not in self.state.config:
            external_ip_path = "terraform/google_cloud/terragrunt/bi-platform/04-external-ip-traefik/external_ip_traefik.txt"
            if Path(external_ip_path).exists():
                with open(external_ip_path, 'r') as f:
                    default_external_ip = f.read().strip()
                click.echo(f"✅ External IP found from infrastructure: {default_external_ip}")
                infra_config['external_ip'] = default_external_ip
                self.state.config['infra_external_ip'] = default_external_ip
            else:
                # Allow user to provide custom external IP if not found
                custom_ip = safe_input(
                    "External IP not found from infrastructure. Enter custom external IP for Traefik load balancer (or press Enter to skip):",
                    default=""
                )
                if custom_ip.strip():
                    infra_config['external_ip'] = custom_ip
                    self.state.config['infra_external_ip'] = custom_ip
                    click.echo(f"✅ Using custom external IP: {custom_ip}")
                else:
                    click.echo("⚠️  No external IP provided. Traefik may not work correctly.")
                    infra_config['external_ip'] = ""
                    self.state.config['infra_external_ip'] = ""
        else:
            infra_config['external_ip'] = self.state.config['infra_external_ip']
        
        # Whitelisted IPs for Traefik
        if 'infra_whitelisted_ips' not in self.state.config:
            if 'gcp_whitelisted_ips' in self.state.config and self.state.config['gcp_whitelisted_ips']:
                # Handle gcp_whitelisted_ips - it should already be a list from GCP configuration
                if isinstance(self.state.config['gcp_whitelisted_ips'], list):
                    default_whitelisted_ips = self.state.config['gcp_whitelisted_ips']
                else:
                    # Fallback: parse as string if it's not a list (strict format, no quotes)
                    default_whitelisted_ips = [ip.strip() for ip in str(self.state.config['gcp_whitelisted_ips']).split(',') if ip.strip()]
                
                # Convert single IP to CIDR format if needed
                if len(default_whitelisted_ips) == 1 and '/' not in default_whitelisted_ips[0]:
                    default_whitelisted_ips = [f"{default_whitelisted_ips[0]}/32"]
                
                click.echo(f"✅ Using whitelisted IPs from infrastructure: {', '.join(default_whitelisted_ips)}")
                infra_config['whitelisted_environment_ips'] = default_whitelisted_ips
                self.state.config['infra_whitelisted_ips'] = default_whitelisted_ips
            else:
                # If gcp_whitelisted_ips is empty or not set, prompt the
                # user. We use a forgiving parser (comma OR whitespace
                # separators), validate each entry as CIDR, and show the
                # parsed result back to the user with a [Y/n] confirm
                # step before saving. This avoids the classic "I pasted
                # 192.168.1.1/32,10.0.0.1/32 and couldn't edit" trap.
                whitelisted_ips_list = _prompt_for_whitelisted_ips(
                    simple_input=self.use_simple_input,
                )
                infra_config['whitelisted_environment_ips'] = whitelisted_ips_list
                self.state.config['infra_whitelisted_ips'] = whitelisted_ips_list
        else:
            # Handle existing configuration - ensure it's a list
            existing_ips = self.state.config['infra_whitelisted_ips']
            if isinstance(existing_ips, str):
                # Parse comma-separated string into list (strict format, no quotes)
                infra_config['whitelisted_environment_ips'] = [ip.strip() for ip in existing_ips.split(',') if ip.strip()]
            else:
                infra_config['whitelisted_environment_ips'] = existing_ips
        
        # External DNS provider + credentials (the wizard writes
        # secrets_dns_* keys; the secret-publishing step will project
        # them into Vault under data-infrastructure-service/external-dns).
        # Loop so the user can pick "← Go back" from the alternatives
        # list and re-answer the cloud-pick question above.
        while True:
            if 'secrets_dns_provider' not in self.state.config:
                dns_config = collect_dns_config(
                    cloud_provider=self.state.config['cloud_provider'],
                    customer=self.state.config['customer'],
                    domain_name=self.state.config['domain_name'],
                    use_simple_input=self.use_simple_input,
                )
                if dns_config is None:
                    # User picked "← Go back" — clear any partial
                    # state keys we set in the previous pass and
                    # re-prompt.
                    for k in [
                        'secrets_dns_provider', 'secrets_dns_zone',
                        'secrets_dns_policy', 'secrets_dns_extra_args',
                        'secrets_dns_extra_args_present',
                        'infra_external_dns_provider',
                        'infra_external_dns_domain_filters',
                    ]:
                        self.state.config.pop(k, None)
                    continue
                self.state.config.update(dns_config)
                self.state.config['infra_external_dns_provider'] = dns_config['secrets_dns_provider']
            else:
                self.state.config.setdefault(
                    'infra_external_dns_provider',
                    self.state.config['secrets_dns_provider'],
                )
            break
        infra_config['dns_provider'] = self.state.config.get('infra_external_dns_provider', 'coredns')

        # External DNS domain filters (kept for backwards compatibility
        # with the existing chart values.yaml which expects this key).
        if 'infra_external_dns_domain_filters' not in self.state.config:
            infra_config['external_dns_domain_filters'] = safe_input(
                "Enter external DNS domain filters:",
                default=self.state.config['domain_name']
            )
            self.state.config['infra_external_dns_domain_filters'] = infra_config['external_dns_domain_filters']
        else:
            infra_config['external_dns_domain_filters'] = self.state.config['infra_external_dns_domain_filters']

        # Cert-manager issuer + credentials (the wizard writes
        # secrets_cert_* keys; the secret-publishing step will project
        # them into Vault under data-infrastructure-service/cert-manager).
        # On-prem defaults to self-signed; cloud defaults to Let's
        # Encrypt with the matching DNS-01 challenge. Loop so the
        # user can pick "← Go back" to redo the external-dns choice.
        while True:
            if 'secrets_cert_provider' not in self.state.config:
                cert_config = collect_cert_manager_config(
                    cloud_provider=self.state.config['cloud_provider'],
                    customer=self.state.config['customer'],
                    domain_name=self.state.config['domain_name'],
                    dns_provider=self.state.config.get('secrets_dns_provider'),
                    state_config=self.state.config,
                    use_simple_input=self.use_simple_input,
                )
                if cert_config is None:
                    # User picked "← Go back" — clear cert keys AND
                    # the synced dns_provider so the dns step re-runs
                    # and cert re-syncs to the new dns choice.
                    for k in [
                        'secrets_cert_provider', 'secrets_cert_email',
                        'secrets_cert_staging', 'secrets_cert_wildcard',
                        'secrets_cert_san', 'secrets_cert_api_url',
                        'secrets_cert_api_key', 'secrets_cert_api_token',
                        'secrets_cert_access_key_id', 'secrets_cert_secret_access_key',
                        'secrets_cert_region', 'secrets_cert_client_id',
                        'secrets_cert_client_secret', 'secrets_cert_subscription_id',
                        'secrets_cert_tenant_id',
                    ]:
                        self.state.config.pop(k, None)
                    # Re-run dns pick too so cert can sync again.
                    for k in ['secrets_dns_provider', 'secrets_dns_zone',
                              'secrets_dns_policy', 'secrets_dns_extra_args',
                              'secrets_dns_extra_args_present',
                              'infra_external_dns_provider']:
                        self.state.config.pop(k, None)
                    continue
                self.state.config.update(cert_config)
            break

        # Display final configuration
        click.echo("\n📋 Final Infrastructure Services Configuration:")
        click.echo(f"  Customer: {self.state.config['customer']}")
        click.echo(f"  Domain: {self.state.config['domain_name']}")
        click.echo(f"  Cloud Provider: {self.state.config['cloud_provider']}")
        click.echo(f"  Project ID: {infra_config['project_id']}")
        click.echo(f"  Region: {self.state.config['project_region']}")
        click.echo(f"  Kubeconfig: {self.state.kubeconfig_path or 'Not configured'}")
        click.echo(f"  External IP: {infra_config['external_ip']}")
        # Display whitelisted IPs properly (handle both lists and strings)
        if isinstance(infra_config['whitelisted_environment_ips'], list):
            click.echo(f"  Whitelisted IPs: {', '.join(infra_config['whitelisted_environment_ips'])}")
        else:
            click.echo(f"  Whitelisted IPs: {infra_config['whitelisted_environment_ips']}")
        click.echo(f"  External DNS Domain Filters: {infra_config['external_dns_domain_filters']}")

        # Deployment mode question — collected once, stored in
        # state.config['deployment_mode']. On first run, we ask.
        # On subsequent runs, the mode is loaded from state (no
        # re-prompt). To change it, either re-run with
        # ``--reset-deployment-mode`` (TODO) or edit the state file.
        if 'deployment_mode' not in self.state.config:
            click.echo()
            click.echo("🚀  Deployment mode")
            click.echo("    'auto' = run all phases end-to-end without")
            click.echo("    stopping (current behavior; recommended for")
            click.echo("    fresh deployments).")
            click.echo("    'phased' = pause between phases so you can")
            click.echo("    inspect / re-run a phase; recommended for")
            click.echo("    development and for recovering from a")
            click.echo("    failed phase.")
            self.state.config['deployment_mode'] = safe_select(
                "Run phases automatically, or step through them?",
                ["auto", "phased"],
            )
            # Save with the default path; deploy_environment passes
            # state_file into run_all_phases anyway, so the saved file
            # path matches.
            self.state.save_state()
        else:
            mode = self.state.config['deployment_mode']
            click.echo(f"🚀  Deployment mode: {mode} (saved from previous run)")

        # Confirm deployment. In phased mode the user already said
        # Yes at the phase level — re-asking here is redundant and
        # noisy. Only re-prompt in auto mode.
        if self.state.config.get('deployment_mode') != 'phased':
            if safe_select("Proceed with infrastructure services deployment?", ['Yes', 'No']) == 'No':
                click.echo("❌ Infrastructure services deployment cancelled")
                return {}

        return infra_config

    def _prepare_service_parameters(self, service_file: str, service_config: dict, infra_config: dict) -> dict:
        """Prepare parameters for a specific service based on its configuration"""
        params = {
            'metadata_collector': self._get_metadata_collector(),
            'cluster_name': f"fast2dev-{self.state.config['customer']}-platform",
            'kube_config_path': self.state.kubeconfig_path,
            'dry_run': self.dry_run,
            'platform_environment': self.state.config.get('platform_environment'),
        }

        # The DeploymentState object is only needed by deployers that
        # read state.config in their chart template context or via
        # _install_raw_extras. Today that's only cert-manager and
        # external-dns — pass it explicitly for those, leave the
        # other deployers alone so we don't widen their __init__
        # signatures with kwargs they'll just ignore.
        if service_file in ("2.0_cert_manager", "3.0_external_dns", "4.0_traefik_lb"):
            params['state'] = self.state
        
        # Add project_id and region only for services that require them
        if 'project_id' in service_config.get('required_params', []):
            # ALWAYS explicitly pass project_id for GCP deployments to ensure services receive the value
            if self.state.config.get('cloud_provider') == 'gcp':
                if self.state.config.get('gcp_project_id'):
                    params['project_id'] = self.state.config['gcp_project_id']
                else:
                    params['project_id'] = f"fast2dev-{self.state.config['customer']}"
            else:
                # For other cloud providers, use the custom logic or None
                params['project_id'] = self.state.config.get('gcp_project_id') or f"fast2dev-{self.state.config['customer']}"
                
        if 'region' in service_config.get('required_params', []):
            if 'project_region' in self.state.config:
                params['region'] = self.state.config['project_region']
        
        # Handle chart versions based on service type
        if service_file == "1.0_secret_operator":
            params['chart_version'] = service_config['chart_version']
            params['hc_vault_chart_version'] = service_config['hc_vault_chart_version']
            params['namespace'] = service_config.get('namespace', 'vault')
            params['domain_name'] = self.state.config.get('domain_name', 'fast2.dev')
        else:
            # Other services have single chart version
            params['chart_version'] = service_config['chart_version']

            if 'pdns_webhook_chart_version' in service_config:
                params['pdns_webhook_chart_version'] = service_config['pdns_webhook_chart_version']

            if 'platform_features' in service_config.get('required_params', []):
                params['platform_features'] = {
                    'bi': self.state.config.get('secrets_data_analysis_platform'),
                    'warehouse': self.state.config.get('secrets_data_warehouse_platform')
                    or self.state.config.get('data_replication_destination_type'),
                    'streaming': (bool(self.state.config['streaming_enabled'])
                                  if 'streaming_enabled' in self.state.config else None),
                }

            # Add common parameters for non-secret-operator services
            if 'domain_name' in service_config.get('required_params', []):
                params['domain_name'] = self.state.config['domain_name']
            
            if 'user_email' in service_config.get('required_params', []):
                params['user_email'] = self.state.config['user_email']
            
            if 'cloud_provider' in service_config.get('required_params', []):
                params['cloud_provider'] = self.state.config['cloud_provider']
            
            if 'namespace' in service_config:
                params['namespace'] = service_config['namespace']
            
            if service_file == "9.0_idp_sso_manager":
                params['upgrade'] = UPGRADE

            # Add service-specific parameters
            if service_file == "3.0_external_dns":
                params['external_dns_domain_filters'] = infra_config.get('external_dns_domain_filters', self.state.config['domain_name'])
                # DNS provider config — pulled from state.config which
                # was written by cli.wizard.collect_dns_config() in
                # Phase 4. If the wizard never ran, all of these fall
                # back to the deployer's defaults (coredns for
                # self-managed, which is what we see in the live pod).
                if 'secrets_dns_provider' in self.state.config:
                    params['dns_provider'] = self.state.config['secrets_dns_provider']
                if 'secrets_dns_zone' in self.state.config:
                    params['dns_zone'] = self.state.config['secrets_dns_zone']
                if 'secrets_dns_policy' in self.state.config:
                    params['dns_policy'] = self.state.config['secrets_dns_policy']
                if 'secrets_dns_extra_args' in self.state.config:
                    params['dns_extra_args'] = self.state.config['secrets_dns_extra_args']
                # secrets_dns_* keys are read by the chart template
                # directly from state.config — they don't need to be
                # passed as kwargs to the deployer.

            if service_file == "4.0_traefik_lb":
                params['external_ip'] = infra_config.get('external_ip', "0.0.0.0")
                # Ensure whitelisted_environment_ips is a list
                whitelisted_ips = infra_config.get('whitelisted_environment_ips', "0.0.0.0/0")
                if isinstance(whitelisted_ips, str):
                    params['whitelisted_environment_ips'] = [whitelisted_ips]
                else:
                    params['whitelisted_environment_ips'] = whitelisted_ips

            # Forward the wizard-collected cert_provider to deployers whose
            # templates branch on it (decoupled from cloud_provider in the
            # self-signed-cert fix). Falls back to "selfsigned" only if the
            # wizard never collected one — that should be impossible in a
            # wizard-driven flow but keeps standalone invocations working.
            if service_file in (
                "4.0_traefik_lb",
                "6.0_services_metrics",
                "7.0_services_monitoring",
            ):
                params['cert_provider'] = (
                    self.state.config.get('secrets_cert_provider')
                    or 'selfsigned'
                )
        
        # Handle skip_metadata by creating a dummy metadata collector
        if params.get('skip_metadata', True):
            class DummyMetadataCollector:
                def add_deployment_record(self, record):
                    click.echo(f"📝 Metadata collection skipped: {record}")
            
            params['metadata_collector'] = DummyMetadataCollector()
        
        # Remove skip_metadata from params as it's not a constructor parameter
        params.pop('skip_metadata', None)
        
        return params

    def _get_metadata_collector(self):
        """Get metadata collector instance"""
        class SimpleMetadataCollector:
            def __init__(self):
                self.deployment_records = []
            
            def add_deployment_record(self, record):
                click.echo(f"📝 Deployment record: {record}")
        
        return SimpleMetadataCollector()

    def _detect_kubeconfig_path(self) -> str:
        """Automatically detect kubeconfig path based on cloud provider"""
        cloud_provider = self.state.config.get('cloud_provider', 'gcp')
        
        # Define kubeconfig paths for different cloud providers
        kubeconfig_paths = {
            'gcp': "terraform/google_cloud/terragrunt/bi-platform/17-kubeconfig/kubeconfig",
            'aws': "terraform/aws_cloud/terragrunt/bi-platform/kubeconfig/kubeconfig",
            'azure': "terraform/azure_cloud/terragrunt/bi-platform/kubeconfig/kubeconfig",
            'self-managed': None  # Self-managed requires user to provide path
        }
        
        default_path = kubeconfig_paths.get(cloud_provider)
        
        if default_path and Path(default_path).exists():
            click.echo(f"✅ Kubeconfig automatically detected: {default_path}")
            return default_path
        elif cloud_provider == 'self-managed':
            click.echo("🔗 Self-managed infrastructure detected - kubeconfig path required")
            return None
        else:
            click.echo(f"⚠️ Kubeconfig not found at expected location: {default_path}")
            return None

    def _collect_kubeconfig_path(self) -> bool:
        """Collect kubeconfig path from user or auto-detect"""
        click.echo("\n🔗 Kubeconfig Configuration")
        
        if self.dry_run:
            self.state.kubeconfig_path = str(PLACEHOLDER_KUBECONFIG)
            self.state.save_state()
            click.echo("[GENERATE-ONLY] Using the placeholder kubeconfig; no cluster is contacted")
            return True

        # Normal mode: try to auto-detect kubeconfig path
        detected_path = self._detect_kubeconfig_path()
        
        if detected_path:
            # Auto-detected path exists, ask user if they want to use it or provide custom
            choice = safe_select(
                "Kubeconfig path detected. What would you like to do?",
                [
                    f"Use detected path: {detected_path}",
                    "Provide custom kubeconfig path"
                ]
            )
            
            if choice.startswith("Use detected path"):
                kubeconfig_path = detected_path
            else:
                kubeconfig_path = safe_input(
                    "Enter path to kubeconfig file",
                    validate=lambda path: Path(path).exists()
                )
        else:
            # No auto-detected path, ask user to provide one
            kubeconfig_path = safe_input(
                "Enter path to kubeconfig file",
                validate=lambda path: Path(path).exists()
            )
        
        if not kubeconfig_path:
            click.echo("❌ No kubeconfig file provided")
            return False
        
        # Verify kubeconfig is valid
        try:
            result = subprocess.run(
                ["kubectl", "--kubeconfig", kubeconfig_path, "cluster-info"],
                capture_output=True,
                text=True,
                timeout=30
            )
            
            if result.returncode == 0:
                click.echo("✅ Kubeconfig is valid and cluster is accessible")
                self.state.kubeconfig_path = kubeconfig_path
                self.state.save_state()
                return True
            else:
                click.echo(f"❌ Invalid kubeconfig: {result.stderr}")
                return False
                
        except subprocess.TimeoutExpired:
            click.echo("❌ Timeout connecting to cluster")
            return False
        except Exception as e:
            click.echo(f"❌ Error validating kubeconfig: {str(e)}")
            return False

    def _use_existing_infrastructure(self) -> bool:
        """Use existing infrastructure with provided kubeconfig"""
        click.echo("🔗 Using existing infrastructure...")
        
        # Use the new kubeconfig collection method
        if self._collect_kubeconfig_path():
            # For GCP, we still need to collect the project ID even when using existing infrastructure
            if self.state.config.get('cloud_provider') == 'gcp':
                self._collect_gcp_project_id_for_existing_infrastructure()
            
            self.state.infrastructure_deployed = True
            self.state.save_state()
            return True
        else:
            return False

    def _collect_gcp_project_id_for_existing_infrastructure(self):
        """Collect GCP project ID when using existing infrastructure"""
        click.echo("\n🏗️ GCP Project ID Configuration")
        click.echo(f"Default project ID would be: fast2dev-{self.state.config['customer']}")
        
        # Only ask if not already set
        if 'gcp_project_id' not in self.state.config or not self.state.config.get('gcp_project_id'):
            custom_project_id = safe_input(
                "Enter GCP project ID (or press Enter to use default)",
                default=f"fast2dev-{self.state.config['customer']}"
            )
            self.state.config['gcp_project_id'] = custom_project_id
            self.state.save_state()
            click.echo(f"✅ GCP Project ID set to: {custom_project_id}")
        else:
            click.echo(f"✅ Using existing GCP Project ID: {self.state.config['gcp_project_id']}")

    UPGRADE_INPUT_PROMPTS = {
        'smtp_host': ("Enter SMTP host:", False),
        'smtp_port': ("Enter SMTP port:", False),
        'smtp_username': ("Enter SMTP username:", False),
        'smtp_password': ("Enter SMTP password:", True),
        'git_provider_access_token': ("Enter Git provider access token (input hidden):", True),
        'bigquery_project_id': ("Enter BigQuery project ID:", False),
        'bigquery_region': ("Enter BigQuery region:", False),
        'data_platform_sa_json': ("Path to the data platform service account JSON file:", False),
        'data_analysis_sa_json': ("Path to the data analysis service account JSON file:", False),
        'data_streaming_sa_json': ("Path to the data streaming service account JSON file:", False),
    }

    def _upgrade_input_prompt(self, key: str) -> tuple[str, bool]:
        for fields in self.WAREHOUSE_CONNECTION_FIELDS.values():
            for name, prompt, _default, hidden in fields:
                if name == key:
                    return prompt, hidden
        return self.UPGRADE_INPUT_PROMPTS.get(
            key, (f"Enter {key.replace('_', ' ')} (input hidden):", True))

    def _ask_upgrade_input(self, key: str) -> str:
        prompt, hidden = self._upgrade_input_prompt(key)
        value = (safe_input_long_credential(prompt) if hidden else safe_input(prompt)).strip()
        if value and key.endswith('_sa_json'):
            path = Path(value).expanduser()
            if not path.is_file():
                click.echo(f"⚠️  {path} not found; leaving it empty")
                return ""
            value = base64.b64encode(path.read_text().strip().encode()).decode()
        return value

    def _collect_upgrade_answers(self, keys: list[str]) -> dict:
        """Answers for install-only secrets: config file first, then the fresh-install prompts."""
        answers = {}
        interactive = not getattr(self, 'non_interactive', False)
        warehouse = self.state.config.get('secrets_data_warehouse_platform')
        other_warehouse_keys = {
            name
            for platform, fields in self.WAREHOUSE_CONNECTION_FIELDS.items() if platform != warehouse
            for name, *_ in fields
        } if warehouse else set()
        for key in keys:
            if key in other_warehouse_keys:
                continue
            state_key = f"secrets_{key}"
            value = self.state.config.get(state_key)
            if not value and interactive:
                value = self._ask_upgrade_input(key)
                if value:
                    self.state.config[state_key] = value
            if value:
                answers[key] = value
        return answers

    def _add_new_template_secrets(self) -> bool:
        """On upgrade, add secrets newer templates define; Vault receives them in phase 4."""
        from utils.secret_structure_upgrade import add_missing_secrets, empty_leaves, needed_install_inputs
        structure_file = vault_structure_path(self.state.config['customer'])
        if not Path(structure_file).exists():
            click.echo("❌ Secret structure file not found; cannot add new secrets")
            return False
        try:
            answers = self._collect_upgrade_answers(needed_install_inputs(structure_file))
            added = add_missing_secrets(structure_file, self.state.config, answers=answers)
            unfilled = empty_leaves(structure_file, added) if added else []
        except Exception as e:
            click.echo(f"❌ Failed to add new template secrets: {e}")
            return False
        if added:
            click.echo(f"🔐 Added {len(added)} new secret entries from the template:")
            for path in added:
                click.echo(f"  - {path}")
        else:
            click.echo("✅ Secret structure already matches the template")
        self._unfilled_secrets = unfilled
        self._print_unfilled_secrets()
        return True

    def _warn_traefik_address_move(self, namespace: str) -> None:
        """Before an upgrade deploys Traefik, say when its load balancer will move to the reserved IP."""
        from utils.readiness import loadbalancer_ip
        reserved = self.state.config.get('infra_external_ip')
        current = loadbalancer_ip(namespace, self.state.kubeconfig_path) if reserved else None
        if current and current != reserved:
            click.echo(f"\n⚠️  Traefik load balancer runs on {current}, not on the reserved IP {reserved}.")
            click.echo(f"   Deploying Traefik moves it to {reserved}. DNS records that still point to {current}")
            click.echo("   stop working until they point to the reserved IP.")

    def _print_unfilled_secrets(self) -> None:
        unfilled = getattr(self, '_unfilled_secrets', None)
        if unfilled:
            click.echo(f"\n⚠️  {len(unfilled)} new secret entries are EMPTY and need a value. "
                       "Fill them in Vault (or add the answers to the deployment configuration file and re-run):")
            for path in unfilled:
                group, key = path.rsplit('/', 1)
                click.echo(f"  - vault kv patch secret/{group} {key}=<value>")

    def phase_2_secrets(self) -> bool:
        """Phase 2: Generate Platform Secrets"""
        click.echo("\n🔐 PHASE 2: Generate Platform Secrets")
        
        if self.state.secrets_generated:
            click.echo("✅ Secrets already generated")
            if UPGRADE:
                return self._add_new_template_secrets()
            return True

        # Check if we have the required configuration
        if not self.state.config:
            click.echo("❌ No configuration found. Please run Phase 1 first.")
            return False

        # Collect additional parameters needed for secrets generation
        secrets_config = self._collect_secrets_parameters()
        
        try:
            # Create CustomerSecretManager instance
            secret_manager = CustomerSecretManager(
                user_email=self.state.config['user_email'],
                customer=self.state.config['customer'],
                domain_name=self.state.config['domain_name'],
                data_analysis_platform=secrets_config['data_analysis_platform'],
                data_warehouse_platform=secrets_config['data_warehouse_platform'],
                bigquery_project_id=secrets_config.get('bigquery_project_id'),
                bigquery_region=secrets_config.get('bigquery_region'),
                data_platform_sa_json=secrets_config['data_platform_sa_json'],
                data_analysis_sa_json=secrets_config['data_analysis_sa_json'],
                data_streaming_sa_json=self._load_streaming_sa_key(),
                project_id=secrets_config['project_id'],
                project_region=self.state.config['project_region'],
                git_provider=secrets_config['git_provider'],
                dag_repo_url=secrets_config['dag_repo_url'],
                data_repo_url=secrets_config['data_repo_url'],
                data_repo_main_branch=secrets_config['data_repo_main_branch'],
                repo_access_method=secrets_config['repo_access_method'],
                cloud_provider=self.state.config['cloud_provider'],
                git_provider_access_token=secrets_config.get('git_provider_access_token'),
                smtp_host=secrets_config.get('smtp_host'),
                smtp_port=secrets_config.get('smtp_port'),
                smtp_username=secrets_config.get('smtp_username'),
                smtp_password=secrets_config.get('smtp_password'),
                **{
                    key: secrets_config[key]
                    for fields in self.WAREHOUSE_CONNECTION_FIELDS.values()
                    for key, *_ in fields
                    if secrets_config.get(key)
                },
                platform_admin_username=secrets_config.get('platform_admin_username') or None,
                platform_admin_email=secrets_config.get('platform_admin_email') or None,
                platform_admin_password=secrets_config.get('platform_admin_password') or None,
                orchestrator_platform=secrets_config.get('orchestrator_platform', 'Airflow')
            )
            
            # Execute secrets generation
            click.echo("🚀 Generating platform secrets...")
            result = secret_manager.run()
            
            if result.get('status') == 'success':
                click.echo("✅ Platform secrets generated successfully")
                for message in result.get('messages', []):
                    click.echo(f"  - {message}")
                
                # If using deploy keys, read and display public keys for repository configuration
                if secrets_config.get('repo_access_method') == 'deploy_keys':
                    self._display_deploy_keys_for_repositories()
                
                self.state.secrets_generated = True
                self.state.save_state()
                return True
            else:
                click.echo(f"❌ Secrets generation failed: {result.get('error', 'Unknown error occurred')}")
                return False

        except Exception as e:
            click.echo(f"❌ Error generating secrets: {str(e)}")
            return False

    def phase_3_repositories(self) -> bool:
        """Phase 3: Configure Data Platform Repositories"""
        click.echo("\n📚 PHASE 3: Configure Data Platform Repositories")
        
        if self.state.repositories_configured:
            click.echo("✅ Repositories already configured")
            return True

        # Check if we have the required configuration
        if not self.state.config:
            click.echo("❌ No configuration found. Please run Phase 1 first.")
            return False

        if not self.state.secrets_generated:
            click.echo("❌ Secrets not generated. Please run Phase 2 first.")
            return False

        # Display deploy keys information - ALWAYS required for data orchestrator service
        # DAGs are pulled from repository using SSH keys regardless of access method
        click.echo("\n⚠️  ATTENTION: Deploy keys are MANDATORY for the Data Orchestrator repository")
        click.echo("Even if 'access_token' was selected, deploy keys are required for DAG execution.")
        click.echo("The data orchestrator service pulls DAGs from the repository using SSH keys.")
        click.echo("")
        
        # Display deploy keys information
        self._display_deploy_keys_for_repositories()
        
        # Check if deploy keys were configured
        if not self._verify_deploy_keys_configured():
            click.echo("❌ Deploy keys not configured in repositories. Please add the deploy keys shown above to your repositories.")
            return False

        # Check DNS nameserver configuration for custom domains
        if not self._verify_dns_nameserver_configuration():
            click.echo("❌ DNS nameserver configuration required. Please configure the nameserver records as shown above.")
            return False

        # Collect repository configuration parameters
        repo_config = self._collect_repository_parameters()
        
        # Check if user cancelled the configuration
        if not repo_config:
            click.echo("❌ Repository configuration cancelled by user")
            return False
        
        try:
            # Import the repository configuration script
            from utils.customer_data_platform_repository_operator import CustomerDataPlatformRepositoryOperator
            
            # Create repository operator instance
            repo_operator = CustomerDataPlatformRepositoryOperator(
                customer=self.state.config['customer'],
                domain=self.state.config['domain_name'],
                git_provider=repo_config['git_provider'],
                repo_authentication=repo_config['repo_access_method'],
                data_orchestrator_repo_url=repo_config['dag_repo_url'],
                data_model_repo_url=repo_config['data_repo_url'],
                global_access_token=repo_config.get('git_provider_access_token'),
                airflow_version=self._data_orchestration_app_version(),
                argo_cli_version=self._argo_cli_version(),
                dry_run=self.dry_run
            )
            
            # Execute repository configuration
            click.echo("🚀 Configuring data platform repositories...")
            result = repo_operator.run()
            
            if result.get('status') == 'success':
                click.echo("✅ Data platform repositories configured successfully")
                for message in result.get('messages', []):
                    click.echo(f"  - {message}")
                
                self.state.repositories_configured = True
                self.state.save_state()
                return True
            else:
                click.echo(f"❌ Repository configuration failed: {result.get('error', 'Unknown error occurred')}")
                return False

        except Exception as e:
            click.echo(f"❌ Error configuring repositories: {str(e)}")
            return False

    def phase_4_infra_services(self) -> bool:
        """Phase 4: Deploy Infrastructure Services"""
        click.echo("\n🔧 PHASE 4: Deploy Infrastructure Services")
        
        if self.state.infra_services_deployed and not UPGRADE:
            click.echo("✅ Infrastructure services already deployed")
            return True

        # Check if we have the required configuration
        if not self.state.config:
            click.echo("❌ No configuration found. Please run Phase 1 first.")
            return False

        # Fix kubeconfig file if needed (for GCP deployments)
        if self.state.config.get('cloud_provider') == 'gcp' and not self.dry_run:
            if not self._fix_kubeconfig_if_needed():
                click.echo("❌ Failed to fix kubeconfig file. Please fix it manually before proceeding.")
                return False

        # Fix missing GCP configuration values
        if self.state.config.get('cloud_provider') == 'gcp':
            self._fix_missing_gcp_config()

        # Handle case where infrastructure is not deployed but user wants to use existing infrastructure
        if not self.state.infrastructure_deployed:
            click.echo("⚠️  Infrastructure not deployed in this session.")
            if not self.non_interactive:
                use_existing = safe_select(
                    "Do you want to use existing infrastructure?",
                    ["Yes, provide kubeconfig", "No, run Phase 1 first"]
                )
                if use_existing == "Yes, provide kubeconfig":
                    if self._use_existing_infrastructure():
                        click.echo("✅ Using existing infrastructure")
                    else:
                        click.echo("❌ Failed to configure existing infrastructure")
                        return False
                else:
                    click.echo("❌ Please run Phase 1 first to deploy infrastructure.")
                    return False
            else:
                click.echo("❌ Infrastructure not deployed. Please run Phase 1 first.")
                return False

        if not self.state.secrets_generated:
            click.echo("❌ Secrets not generated. Please run Phase 2 first.")
            return False

        if not self.state.repositories_configured:
            click.echo("❌ Repositories not configured. Please run Phase 3 first.")
            return False

        # Check if kubeconfig is available
        if not self.state.kubeconfig_path or not Path(self.state.kubeconfig_path).exists():
            click.echo("⚠️ Kubeconfig not found. Attempting to detect or collect kubeconfig path...")
            if not self._collect_kubeconfig_path():
                click.echo("❌ Kubeconfig configuration failed. Please ensure Phase 1 completed successfully or provide a valid kubeconfig path.")
                return False

        # Collect infrastructure services configuration
        infra_config = self._collect_infrastructure_services_parameters()
        
        # Check if user cancelled the deployment
        if not infra_config:
            click.echo("❌ Infrastructure services deployment cancelled by user")
            return False
        
        try:
            # Set KUBECONFIG environment variable
            os.environ['KUBECONFIG'] = self.state.kubeconfig_path

            # Load infrastructure services configuration
            config_path = "cli/config/infrastructure_services_config.json"
            if not Path(config_path).exists():
                click.echo(f"❌ Infrastructure services configuration not found: {config_path}")
                return False
            
            with open(config_path, 'r') as f:
                services_config = json.load(f)['infrastructure_services']
            
            # Deploy infrastructure services in order
            services_to_deploy = [
                ("Secret Operator", "1.0_secret_operator"),
                ("Cert Manager", "2.0_cert_manager"),
                ("External DNS", "3.0_external_dns"),
                ("Traefik Load Balancer", "4.0_traefik_lb"),
                ("StackGres PostgreSQL", "5.0_stackgres_postgresql"),
                ("Services Metrics", "6.0_services_metrics"),
                ("Services Monitoring", "7.0_services_monitoring"),
                ("Cluster Cleaner", "8.0_cluster_cleaner"),
                ("IDP SSO Manager", "9.0_idp_sso_manager"),
                ("Cluster PVC Autoscaler", "10.0_cluster_pvc_autoscaller")
            ]
            
            click.echo("🚀 Deploying infrastructure services...")
            self._reconcile_secret_operator_state()
            
            # Show current deployment status
            deployed_services = []
            pending_services = []
            for service_name, service_file in services_to_deploy:
                if self.state.is_service_deployed("infrastructure_services", service_file):
                    deployed_services.append(service_name)
                else:
                    pending_services.append(service_name)
            
            if deployed_services:
                click.echo(f"✅ Already deployed: {', '.join(deployed_services)}")
            if pending_services:
                click.echo(f"⏳ Pending deployment: {', '.join(pending_services)}")

            # ── Service-level phased control (sequential) ─────────────
            # In phased mode we DO NOT pre-select via a bulk multi-select.
            # Instead, we prompt the user per-service inside the loop
            # below ("Deploy <service>?  [Skip/Yes/Abort]"). Default
            # answer is Skip — the user explicitly opts in to each
            # service they want deployed in this run.
            is_phased = (
                self.state.config.get("deployment_mode") == "phased"
                and bool(pending_services)
            )
            if is_phased:
                click.echo("")
                click.echo("📋  Service-level phased control")
                click.echo(f"    {len(pending_services)} pending infrastructure services.")
                click.echo("    For each: pick Yes to deploy, Skip, or Abort.")
                click.echo("    Default answer: Skip — opt in per-service.")

            deployed_count = 0
            failed_count = 0
            failed_services: set = set()
            total_services = len(services_to_deploy)

            for service_name, service_file in services_to_deploy:
                # Check if service is already deployed
                if not service_selected(service_file):
                    continue
                if self.state.is_service_deployed("infrastructure_services", service_file) and not UPGRADE:
                    click.echo(f"\n⏭️  Skipping {service_name} (already deployed)")
                    deployed_count += 1
                    continue
                reason = blocked_by(service_file, failed_services,
                                    lambda d: self.state.is_service_deployed("infrastructure_services", d))
                if reason:
                    click.echo(f"\n⛔ {service_name} not deployed: {reason}")
                    failed_services.add(service_file)
                    self.state.mark_service_failed("infrastructure_services", service_file, reason)
                    self.state.save_state()
                    failed_count += 1
                    continue

                if UPGRADE and service_file == "4.0_traefik_lb":
                    self._warn_traefik_address_move(services_config[service_file].get('namespace', 'traefik-ingress'))

                # Service-level phased gate. In non-phased mode
                # deploy every service automatically. In phased mode
                # ask the user per-service (one by one) whether to
                # deploy. Default: Skip.
                if is_phased:
                    click.echo(f"\n   🔧 {service_name} (awaiting your decision)")
                    ans = safe_select(
                        f"   Deploy {service_name}?",
                        ["Skip", "Yes", "Abort"],
                        default="Yes",
                    )
                    if ans == "Abort":
                        click.echo("❌ Phase aborted by user.")
                        return False
                    if ans != "Yes":
                        click.echo(
                            f"⏭️  Skipping {service_name} (user chose Skip)"
                        )
                        continue
                    click.echo(f"   ✅ {service_name} queued for deploy")
                else:
                    click.echo(f"\n   🔧 Deploying {service_name}...")
                
                self.state.mark_service_started("infrastructure_services", service_file)
                self.state.save_state()

                # Get service configuration
                if service_file not in services_config:
                    click.echo(f"⚠️ Configuration not found for {service_name}")
                    continue
                
                service_config = services_config[service_file]
                
                # Import the service module dynamically using importlib
                import importlib.util
                import sys
                
                # Construct the full path to the service file
                service_path = f"deployers/services/infra_services/{service_file}.py"
                
                if not Path(service_path).exists():
                    click.echo(f"❌ Service file not found: {service_path}")
                    continue
                
                # Load the module
                spec = importlib.util.spec_from_file_location(service_file, service_path)
                service_module = importlib.util.module_from_spec(spec)
                sys.modules[service_file] = service_module
                spec.loader.exec_module(service_module)
                
                # Get the service class (assuming it's the only class in the module)
                service_class = None
                
                # Define expected class names for each service
                expected_class_names = {
                    "1.0_secret_operator": "SecretManager",
                    "2.0_cert_manager": "CertManager", 
                    "3.0_external_dns": "ExternalDNS",
                    "4.0_traefik_lb": "TraefikIngress",
                    "5.0_stackgres_postgresql": "StackgresPostgresqlDeployer",
                    "6.0_services_metrics": "PlatformServicesMetrics",
                    "7.0_services_monitoring": "PlatformMonitoring",
                    "8.0_cluster_cleaner": "Platformk8sCleaner",
                    "9.0_idp_sso_manager": "IdpSsoManager",
                    "10.0_cluster_pvc_autoscaller": "Platformk8sPvcAutoscaler"
                }
                
                expected_class_name = expected_class_names.get(service_file)
                
                for attr_name in dir(service_module):
                    attr = getattr(service_module, attr_name)
                    if isinstance(attr, type) and attr_name != 'MetadataCollector':
                        # Look for the expected class name first
                        if expected_class_name and attr_name == expected_class_name:
                            service_class = attr
                            break
                        # If no expected class name or not found, take the first class that's not a built-in or imported
                        elif not expected_class_name and not attr_name.startswith('_') and attr_name not in ['Environment', 'BaseLoader', 'Extension']:
                            service_class = attr
                            break
                
                if not service_class:
                    click.echo(f"❌ Service class not found in {service_file}")
                    continue
                
                # Prepare service parameters
                params = self._prepare_service_parameters(service_file, service_config, infra_config)
                
                # Create metadata collector
                metadata_collector = self._get_metadata_collector()
                
                # Create and deploy the service
                if 'customer' not in params:
                    params['customer'] = self.state.config['customer']
                service_instance = service_class(**params)
                
                service_instance.metadata_collector = metadata_collector
                
                try:
                    gate_start = time.time()
                    deployment_result = service_instance.run()
                    
                    if deployment_result:
                        if not self.dry_run:
                            run_gate(service_file, service_instance, log=click.echo, since=gate_start)
                        click.echo(f"✅ {service_name} deployed successfully")
                        deployed_count += 1
                        
                        # Mark service as deployed
                        self.state.mark_service_deployed("infrastructure_services", service_file, {
                            'deployment_result': str(deployment_result),
                            'deployed_at': datetime.now().isoformat()
                        })
                        # Persist now so an abort/crash later in the phase
                        # does not forget services that already succeeded.
                        self.state.save_state()
                        
                    else:
                        click.echo(f"❌ {service_name} deployment failed")
                        failed_services.add(service_file)
                        self.state.mark_service_failed("infrastructure_services", service_file, "deployment failed")
                        self.state.save_state()
                        failed_count += 1

                except GateError as e:
                    click.echo(f"❌ {service_name} is not ready: {e}")
                    failed_services.add(service_file)
                    self.state.mark_service_failed("infrastructure_services", service_file, str(e))
                    self.state.save_state()
                    failed_count += 1
                    continue
                except Exception as e:
                    click.echo(f"❌ Error deploying {service_name}: {str(e)}")
                    failed_services.add(service_file)
                    self.state.mark_service_failed("infrastructure_services", service_file, str(e))
                    self.state.save_state()
                    failed_count += 1
                    continue

            # Count how many selected services are actually deployed
            deployed_services_count = sum(1 for _, service_file in services_to_deploy if service_selected(service_file) and self.state.is_service_deployed("infrastructure_services", service_file))

            # Update overall phase status — only complete when no service failed
            if failed_count == 0 and (deployed_count > 0 or all(self.state.is_service_deployed("infrastructure_services", service_file) for _, service_file in services_to_deploy if service_selected(service_file))):
                self.state.infra_services_deployed = True
                self.state.save_state()
                click.echo(f"\n✅ Phase 4 completed: {deployed_services_count}/{total_services} services deployed")

                # First-time after Phase 4: show the password once (not in generate-only).
                self._display_keycloak_configuration_info(show_password=not self.dry_run)

                return True
            else:
                self.state.save_state()
                click.echo(f"\n❌ Phase 4 incomplete: {deployed_services_count}/{total_services} services deployed, {failed_count} failed — re-run to retry the rest")
                return False
                
        except Exception as e:
            click.echo(f"❌ Error during infrastructure services deployment: {str(e)}")
            return False

    def _extract_keycloak_credentials(self, deployment_result: str) -> dict:
        """Extract Keycloak credentials from deployment result"""
        try:
            # Parse the deployment result string
            import ast
            result_dict = ast.literal_eval(deployment_result)
            
            if 'credentials' in result_dict:
                return result_dict['credentials']
            else:
                return {}
        except BaseException:
            return {}
    
    def _display_keycloak_configuration_info(self, show_password: bool = False):
        """Display Keycloak setup info. Password only when explicitly requested."""
        # Check if IDP SSO Manager was deployed
        idp_service = self.state.deployed_services.get("infrastructure_services", {}).get("9.0_idp_sso_manager")
        
        if not idp_service or not idp_service.get('deployed'):
            return
        
        click.echo("\n🔐 KEYCLOAK CONFIGURATION INFORMATION")
        click.echo("=" * 60)
        
        # Extract credentials
        deployment_result = idp_service.get('deployment_info', {}).get('deployment_result', '')
        credentials = self._extract_keycloak_credentials(deployment_result)
        
        # Construct Keycloak admin console URL
        customer = self.state.config.get('customer', 'unknown')
        domain = self.state.config.get('domain_name', 'unknown')
        keycloak_url = f"https://login.{customer}.{domain}"
        
        if credentials:
            click.echo("🌐 Keycloak Admin Console:")
            click.echo(f"  URL: {keycloak_url}")
            click.echo("")
            click.echo("📋 Keycloak Admin Credentials:")
            click.echo(f"  Username: {credentials.get('username', 'Not available')}")
            if show_password:
                click.echo(f"  Password: {credentials.get('password', 'Not available')}")
            else:
                click.echo("  Password: saved in deployment state")
                click.echo("  Show it: f2dev keycloak")
            click.echo("")
        
        click.echo("📁 Platform Realm:")
        click.echo(f"  Realm: {customer} (imported automatically when Keycloak starts)")
        admin = self._platform_admin_info()
        if admin:
            click.echo(f"  Platform administrator: {admin.get('username')}")
            if show_password:
                click.echo(f"  Temporary password: {admin.get('password')}")
            else:
                click.echo("  Temporary password: f2dev keycloak")
            click.echo("  The password must be changed at first sign-in.")
        else:
            click.echo("  Platform administrator: not configured; create the first user in the Keycloak admin console")
        click.echo("")
        
        click.echo("🔧 Next Steps:")
        click.echo(f"  1. Sign in to the platform at https://{customer}.{domain} as the platform administrator")
        click.echo("  2. Add users and identity providers in the Keycloak admin console if needed")
        click.echo("")
        
        click.echo("⚠️  IMPORTANT: Keep these credentials secure!")
        click.echo("=" * 60)

    def _display_backup_notice(self) -> None:
        """Tell the operator which data the installer does not back up."""
        click.echo("")
        click.echo("💾 Backups are not configured by the installer")
        click.echo("  Set them up before the platform holds data you cannot lose:")
        click.echo("  - PostgreSQL: StackGres cluster 'fast2dev-global-psql' in namespace 'global-postgresql'")
        click.echo("    (all service databases). Add an SGObjectStorage and a backup schedule to the SGCluster.")
        click.echo("  - Vault: namespace 'vault'. Snapshot the Vault volume and keep the unseal key and")
        click.echo("    root token from Secret 'vault-init' in a safe place outside the cluster.")
        click.echo("  - Object storage: RustFS buckets in namespace 'global-object-storage' (replication data, logs, artifacts).")
        click.echo("  - Persistent volumes of the other services: use volume snapshots of your storage class.")
        click.echo("  Your dbt and DAG code lives in your Git repositories and is not affected.")

    WAREHOUSE_CONNECTION_FIELDS = {
        'snowflake': (
            ('snowflake_account', "Enter Snowflake account identifier:", "", False),
            ('snowflake_user', "Enter Snowflake user:", "", False),
            ('snowflake_warehouse', "Enter Snowflake warehouse:", "", False),
            ('snowflake_database', "Enter Snowflake database:", "", False),
            ('snowflake_password',
             "Enter Snowflake password (input hidden, leave empty to use the generated key pair):", "", True),
        ),
        'redshift': (
            ('redshift_host', "Enter Redshift host:", "", False),
            ('redshift_port', "Enter Redshift port:", "5439", False),
            ('redshift_database', "Enter Redshift database:", "", False),
            ('redshift_user', "Enter Redshift user:", "", False),
            ('redshift_password', "Enter Redshift password (input hidden):", "", True),
        ),
        'motherduck': (
            ('motherduck_database', "Enter MotherDuck database:", "", False),
            ('motherduck_token', "Enter MotherDuck token (input hidden):", "", True),
        ),
    }

    def _collect_warehouse_connection(self, secrets_config: dict) -> None:
        """Connection settings for a Snowflake, Redshift or MotherDuck warehouse. BigQuery is collected with the GCP settings."""
        fields = self.WAREHOUSE_CONNECTION_FIELDS.get(secrets_config.get('data_warehouse_platform'), ())
        for key, prompt, default, hidden in fields:
            state_key = f"secrets_{key}"
            if self.state.config.get(state_key):
                secrets_config[key] = self.state.config[state_key]
                continue
            value = safe_input_long_credential(prompt) if hidden else safe_input(prompt, default=default)
            secrets_config[key] = value
            if value:
                self.state.config[state_key] = value

    def _platform_admin_info(self) -> dict:
        """Platform administrator entry from the generated secrets, or {} when not configured."""
        try:
            with open(vault_structure_path(self.state.config['customer']), 'r') as f:
                admin = json.load(f).get('idp-sso', {}).get('platform-admin', {})
        except (OSError, KeyError, json.JSONDecodeError):
            return {}
        if admin.get('username') in (None, '', 'EMPTY') or admin.get('password') in (None, '', 'EMPTY'):
            return {}
        return admin

    def _platform_realm_ready(self) -> bool:
        """True when Keycloak serves the platform realm."""
        import urllib.error
        import urllib.request
        customer = self.state.config.get('customer')
        domain = self.state.config.get('domain_name')
        url = f"https://login.{customer}.{domain}/realms/{customer}/.well-known/openid-configuration"
        try:
            with urllib.request.urlopen(url, timeout=15) as response:
                return response.status == 200
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def _verify_keycloak_configuration(self) -> bool:
        """Verify that Keycloak SSO is properly configured"""
        click.echo("\n🔐 Keycloak SSO Configuration Verification")
        click.echo("=" * 50)
        if self.dry_run:
            click.echo("[GENERATE-ONLY] Keycloak is checked during deployment; the realm file was generated in phase 4")
            return True

        # Check if IDP SSO Manager was deployed
        idp_service = self.state.deployed_services.get("infrastructure_services", {}).get("9.0_idp_sso_manager")
        
        if not idp_service or not idp_service.get('deployed'):
            click.echo("❌ IDP SSO Manager not deployed. Please complete Phase 4 first.")
            return False
        
        # Extract credentials
        deployment_result = idp_service.get('deployment_info', {}).get('deployment_result', '')
        credentials = self._extract_keycloak_credentials(deployment_result)
        
        if not credentials:
            credentials = {"username": "see f2dev keycloak"}
        
        # Display current configuration
        customer = self.state.config.get('customer', 'unknown')
        domain = self.state.config.get('domain_name', 'unknown')
        keycloak_url = f"https://login.{customer}.{domain}"
        
        click.echo("📋 Current Keycloak Configuration:")
        click.echo(f"  Admin Console URL: {keycloak_url}")
        click.echo(f"  Username: {credentials.get('username', 'Not available')}")
        click.echo("  Password: saved in deployment state")
        click.echo("  Show it: f2dev keycloak")
        click.echo(f"  Realm: {customer}")
        click.echo("")

        if self._platform_realm_ready():
            click.echo("✅ Keycloak serves the platform realm")
            return True
        click.echo("⚠️ The platform realm did not answer at the login host (DNS or certificate may not be ready yet).")
        
        # Check if we should skip confirmations
        skip_confirmations = self.state.config.get('skip_confirmations', False)
        if skip_confirmations:
            click.echo("⚠️  Skipping confirmations as configured")
        else:
            click.echo("ℹ️  Confirmations will be shown for critical steps (e.g., Keycloak configuration)")
        
        # Ask user to confirm Keycloak configuration
        click.echo("🔧 Keycloak Checks:")
        click.echo("  1. Open the Keycloak admin console URL above")
        click.echo(f"  2. Confirm the realm '{customer}' exists (it is imported when Keycloak starts)")
        click.echo("")
        
        # Ask user if they have completed the configuration
        configuration_choice = safe_select(
            "Is the platform realm available in Keycloak?",
            [
                "Yes, Keycloak is configured and ready",
                "No, I need to configure Keycloak first",
                "Skip this verification (not recommended)"
            ]
        )
        
        if configuration_choice == "Yes, Keycloak is configured and ready":
            click.echo("✅ Keycloak SSO configuration verified")
            return True
        elif configuration_choice == "No, I need to configure Keycloak first":
            click.echo("⚠️ Please configure Keycloak SSO before proceeding with data services.")
            click.echo("   You can use the credentials shown above.")
            click.echo("   Run 'f2dev config' to see all configuration details.")
            
            # Show detailed help
            self._show_keycloak_setup_help()
            return False
        else:  # Skip verification
            click.echo("⚠️ Skipping Keycloak verification (data services may not work correctly)")
            return True

    def phase_5_data_services(self) -> bool:
        """Phase 5: Deploy Data Services"""
        click.echo("\n📊 PHASE 5: Deploy Data Services")
        
        if self.state.data_services_deployed and not UPGRADE:
            click.echo("✅ Data services already deployed")
            return True

        # Check if we have the required configuration
        if not self.state.config:
            click.echo("❌ No configuration found. Please run Phase 1 first.")
            return False

        # Handle case where infrastructure is not deployed but user wants to use existing infrastructure
        if not self.state.infrastructure_deployed:
            click.echo("⚠️  Infrastructure not deployed in this session.")
            if not self.non_interactive:
                use_existing = safe_select(
                    "Do you want to use existing infrastructure?",
                    ["Yes, provide kubeconfig", "No, run Phase 1 first"]
                )
                if use_existing == "Yes, provide kubeconfig":
                    if self._use_existing_infrastructure():
                        click.echo("✅ Using existing infrastructure")
                    else:
                        click.echo("❌ Failed to configure existing infrastructure")
                        return False
                else:
                    click.echo("❌ Please run Phase 1 first to deploy infrastructure.")
                    return False
            else:
                click.echo("❌ Infrastructure not deployed. Please run Phase 1 first.")
                return False

        if not self.state.secrets_generated:
            click.echo("❌ Secrets not generated. Please run Phase 2 first.")
            return False

        if not self.state.repositories_configured:
            click.echo("❌ Repositories not configured. Please run Phase 3 first.")
            return False

        if not self.state.infra_services_deployed:
            click.echo("❌ Infrastructure services not deployed. Please run Phase 4 first.")
            return False

        # Check if kubeconfig is available
        if not self.state.kubeconfig_path or not Path(self.state.kubeconfig_path).exists():
            click.echo("⚠️ Kubeconfig not found. Attempting to detect or collect kubeconfig path...")
            if not self._collect_kubeconfig_path():
                click.echo("❌ Kubeconfig configuration failed. Please ensure Phase 1 completed successfully or provide a valid kubeconfig path.")
                return False

        # Fix kubeconfig file if needed (for GCP deployments)
        if self.state.config.get('cloud_provider') == 'gcp' and not self.dry_run:
            if not self._fix_kubeconfig_if_needed():
                click.echo("❌ Failed to fix kubeconfig file. Please fix it manually before proceeding.")
                return False

        # Fix missing GCP configuration values
        if self.state.config.get('cloud_provider') == 'gcp':
            self._fix_missing_gcp_config()

        # Check if Keycloak SSO is configured (prerequisite)
        if not self._verify_keycloak_configuration():
            click.echo("❌ Keycloak SSO is not configured. Please complete Keycloak configuration before deploying data services.")
            return False

        # Collect data services configuration
        data_config = self._collect_data_services_parameters()

        # Check if user cancelled the deployment
        if not data_config:
            click.echo("❌ Data services deployment cancelled by user")
            return False

        self.state.save_state()
        
        try:
            # Set KUBECONFIG environment variable
            os.environ['KUBECONFIG'] = self.state.kubeconfig_path
            
            # Load data services configuration
            config_path = "cli/config/data_services_config.json"
            if not Path(config_path).exists():
                click.echo(f"❌ Data services configuration not found: {config_path}")
                return False
            
            with open(config_path, 'r') as f:
                services_config = json.load(f)['data_services']
            
            # Deploy data services in order
            services_to_deploy = [
                ("CICD Workload Runner", "1.0_cicd_workload_runner"),
                ("Object Storage Operator", "2.0_object_storage_operator"),
                ("Services Logs", "2.5_services_logs"),
                ("Argo Workflows", "3.0_data_cicd_workflows"),
                ("Data Replication", "4.0_data_replication"),
                ("Data Streaming", "4.5_data_streaming"),
                ("Data Orchestration", "5.0_data_orchestration"),
                ("Data Modeling", "6.0_data_modeling"),
                ("Data Governance", "7.0_data_governance"),
                ("Data Analysis", "8.0_data_analysis"),
                ("Fast2Dev Control Plane", "12.0_control_plane"),
                ("Data MCP Hub", "13.0_data_mcp_hub"),
            ]
            if not self.state.config.get('streaming_enabled'):
                services_to_deploy = [s for s in services_to_deploy if s[1] != "4.5_data_streaming"]
            if not self._bi_enabled():
                services_to_deploy = [s for s in services_to_deploy if s[1] != "8.0_data_analysis"]
                click.echo("ℹ️ Data analysis platform is 'none': skipping the BI tool (use your external BI)")
                if self.state.is_service_deployed("data_services", "8.0_data_analysis"):
                    click.echo("   A BI tool from an earlier install is still running and is left in place. "
                               "To remove it: helm uninstall data-analysis-hub -n data-analysis")
            
            click.echo("🚀 Deploying data services...")
            
            # Show current deployment status
            deployed_services = []
            pending_services = []
            for service_name, service_file in services_to_deploy:
                if self.state.is_service_deployed("data_services", service_file):
                    deployed_services.append(service_name)
                else:
                    pending_services.append(service_name)
            
            if deployed_services:
                click.echo(f"✅ Already deployed: {', '.join(deployed_services)}")
            if pending_services:
                click.echo(f"⏳ Pending deployment: {', '.join(pending_services)}")
            click.echo("")

            # Service-level phased control (matches infra services).
            # Phased mode = prompt per-service; default Skip.
            is_phased = (
                self.state.config.get("deployment_mode") == "phased"
                and bool(pending_services)
            )
            if is_phased:
                click.echo("📋  Service-level phased control")
                click.echo(f"    {len(pending_services)} pending data services.")
                click.echo("    For each: pick Yes to deploy, Skip, or Abort.")
                click.echo("    Default answer: Skip — opt in per-service.")
                click.echo("")

            deployed_count = 0
            failed_count = 0
            failed_services: set = set()
            total_services = len(services_to_deploy)

            for service_name, service_file in services_to_deploy:
                # Check if service is already deployed
                if not service_selected(service_file):
                    continue
                if self.state.is_service_deployed("data_services", service_file) and not UPGRADE:
                    click.echo(f"⏭️  Skipping {service_name} (already deployed)")
                    deployed_count += 1
                    continue
                reason = blocked_by(service_file, failed_services,
                                    lambda d: self.state.is_service_deployed("data_services", d))
                if reason:
                    click.echo(f"⛔ {service_name} not deployed: {reason}")
                    failed_services.add(service_file)
                    self.state.mark_service_failed("data_services", service_file, reason)
                    self.state.save_state()
                    failed_count += 1
                    continue

                # Per-service phased gate; non-phased = deploy every pending service.
                if is_phased:
                    click.echo(f"   🔧 {service_name} (awaiting your decision)")
                    ans = safe_select(
                        f"   Deploy {service_name}?",
                        ["Skip", "Yes", "Abort"],
                        default="Yes",
                    )
                    if ans == "Abort":
                        click.echo("❌ Phase aborted by user.")
                        return False
                    if ans != "Yes":
                        click.echo(
                            f"⏭️  Skipping {service_name} (user chose Skip)"
                        )
                        continue
                    click.echo(f"   ✅ {service_name} queued for deploy")
                else:
                    click.echo(f"🔧 Deploying {service_name}...")
                
                self.state.mark_service_started("data_services", service_file)
                self.state.save_state()

                # Get service configuration
                if service_file not in services_config:
                    click.echo(f"⚠️ Configuration not found for {service_name}")
                    continue
                
                service_config = services_config[service_file]
                
                # Import the service module dynamically using importlib
                import importlib.util
                import sys
                
                # Construct the full path to the service file
                service_path = f"deployers/services/data_services/{service_file}.py"
                
                if not Path(service_path).exists():
                    click.echo(f"❌ Service file not found: {service_path}")
                    continue
                
                # Load the module
                spec = importlib.util.spec_from_file_location(service_file, service_path)
                service_module = importlib.util.module_from_spec(spec)
                sys.modules[service_file] = service_module
                spec.loader.exec_module(service_module)
                
                # Get the service class (assuming it's the only class in the module)
                service_class = None
                
                # Define expected class names for each data service
                expected_class_names = {
                    "1.0_cicd_workload_runner": "Platformk8sGitRunner",
                    "2.0_object_storage_operator": "PlatformObjectStorage",
                    "2.5_services_logs": "PlatformServicesLogs",
                    "3.0_data_cicd_workflows": "PlatformDataCicdWorkflows",
                    "4.0_data_replication": "PlatformDataReplication",
                    "4.5_data_streaming": "PlatformDataStreaming",
                    "5.0_data_orchestration": "PlatformDataOrchestration",
                    "6.0_data_modeling": "PlatformDataModeling",
                    "7.0_data_governance": "DataGovernanceDeployer",
                    "8.0_data_analysis": "DataAnalysisDeployer",
                    "12.0_control_plane": "ControlPlaneDeployer",
                    "13.0_data_mcp_hub": "PlatformMcpHub",
                }
                
                expected_class_name = expected_class_names.get(service_file)
                
                for attr_name in dir(service_module):
                    attr = getattr(service_module, attr_name)
                    if isinstance(attr, type) and attr_name != 'MetadataCollector':
                        # Look for the expected class name first
                        if expected_class_name and attr_name == expected_class_name:
                            service_class = attr
                            break
                        # If no expected class name or not found, take the first class that's not a built-in or imported
                        elif not expected_class_name and not attr_name.startswith('_') and attr_name not in ['Environment', 'BaseLoader', 'Extension']:
                            service_class = attr
                            break
                
                if not service_class:
                    click.echo(f"❌ Service class not found in {service_file}")
                    continue
                
                # Prepare service parameters
                params = self._prepare_data_service_parameters(service_file, service_config, data_config)
                
                # Create metadata collector
                metadata_collector = self._get_metadata_collector()

                # Create and deploy the service
                service_instance = service_class(**params)
                service_instance.metadata_collector = metadata_collector
                # Wire the live CLI state so the deployer can read
                # DNS provider / cert provider / cert email from
                # state.config (matches the pattern in 4.0_traefik_lb).
                if hasattr(service_instance, 'state') and getattr(service_instance, 'state', None) is None:
                    service_instance.state = self.state
                
                try:
                    gate_start = time.time()
                    deployment_result = service_instance.run()
                    
                    if deployment_result:
                        if not self.dry_run:
                            run_gate(service_file, service_instance, log=click.echo, since=gate_start)
                        click.echo(f"✅ {service_name} deployed successfully")
                        deployed_count += 1
                        
                        # Mark service as deployed
                        self.state.mark_service_deployed("data_services", service_file, {
                            'deployment_result': str(deployment_result),
                            'deployed_at': datetime.now().isoformat()
                        })
                        # Persist now so an abort/crash later in the phase
                        # does not forget services that already succeeded.
                        self.state.save_state()
                        
                    else:
                        click.echo(f"❌ {service_name} deployment failed")
                        failed_services.add(service_file)
                        self.state.mark_service_failed("data_services", service_file, "deployment failed")
                        self.state.save_state()
                        failed_count += 1

                except GateError as e:
                    click.echo(f"❌ {service_name} is not ready: {e}")
                    failed_services.add(service_file)
                    self.state.mark_service_failed("data_services", service_file, str(e))
                    self.state.save_state()
                    failed_count += 1
                    continue
                except Exception as e:
                    click.echo(f"❌ Error deploying {service_name}: {str(e)}")
                    failed_services.add(service_file)
                    self.state.mark_service_failed("data_services", service_file, str(e))
                    self.state.save_state()
                    failed_count += 1
                    continue
            
            # Update overall phase status. Only mark the phase complete when
            # NOTHING failed this run — a partial deploy must not advance to
            # Phase 6 or report success (mirrors the Phase 4 gate).
            deployed_services_count = sum(1 for _, service_file in services_to_deploy if self.state.is_service_deployed("data_services", service_file))
            if failed_count == 0 and (deployed_count > 0 or all(self.state.is_service_deployed("data_services", service_file) for _, service_file in services_to_deploy)):
                self.state.data_services_deployed = True
                self.state.save_state()

                click.echo(f"\n✅ Phase 5 completed: {deployed_services_count}/{total_services} services deployed")

                # Display ARGO_WORKFLOW_SA_TOKEN configuration instructions
                self._display_argo_workflow_sa_token_instructions()

                return True
            else:
                click.echo(f"\n❌ Phase 5 incomplete: {deployed_services_count}/{total_services} services deployed, {failed_count} failed — re-run to retry the rest")
                return False
                
        except Exception as e:
            click.echo(f"❌ Error during data services deployment: {str(e)}")
            return False

    def _fetch_argo_workflow_sa_token(self) -> str:
        """Fetch ARGO_WORKFLOW_SA_TOKEN from Kubernetes secrets"""
        try:
            # In dry-run mode, skip actual secret fetching
            if self.dry_run:
                click.echo("[GENERATE-ONLY] ARGO_WORKFLOW_SA_TOKEN is created by the cluster; set it in your Git repository after deploying")
                return None
            
            # Set KUBECONFIG environment variable
            if self.state.kubeconfig_path:
                os.environ['KUBECONFIG'] = self.state.kubeconfig_path
            
            # Get the secret
            cmd = [
                'kubectl', 'get', 'secret',
                ARGO_SUBMITTER_TOKEN_SECRET,
                '-n', 'data-cicd-workflows',
                '-o', 'jsonpath={.data.token}'
            ]
            
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            
            if result.returncode == 0 and result.stdout.strip():
                # Decode the base64 encoded token
                token = base64.b64decode(result.stdout.strip()).decode('utf-8')
                return token
            else:
                self.log_and_echo(f"Failed to fetch ARGO_WORKFLOW_SA_TOKEN: {result.stderr}", "warning")
                return None
                
        except Exception as e:
            self.log_and_echo(f"Error fetching ARGO_WORKFLOW_SA_TOKEN: {str(e)}", "warning")
            return None

    def _display_gitlab_cicd_instructions(self, token: str, data_repo_url: str):
        """Display GitLab CI/CD configuration instructions"""
        click.echo("\n" + "="*80)
        click.echo("🔧 GITLAB CI/CD CONFIGURATION REQUIRED")
        click.echo("="*80)
        click.echo(f"\n📋 Repository: {data_repo_url}")
        click.echo("\n🔑 ARGO_WORKFLOW_SA_TOKEN:")
        click.echo(f"   {token}")
        click.echo("\n📝 Configuration Steps:")
        click.echo("   1. Navigate to your GitLab repository")
        click.echo("   2. Go to Settings → CI/CD")
        click.echo("   3. Expand the 'Variables' section")
        click.echo("   4. Click 'Add variable'")
        click.echo("   5. Set the following:")
        click.echo("      • Key: ARGO_WORKFLOW_SA_TOKEN")
        click.echo("      • Value: [Copy the token above]")
        click.echo("      • Type: Variable")
        click.echo("      • Environment scope: All (default)")
        click.echo("      • Protect variable: ✓ (recommended)")
        click.echo("      • Mask variable: ✓ (recommended)")
        click.echo("   6. Click 'Add variable'")
        click.echo("\n✅ This token is required for Argo Workflows to authenticate with your Kubernetes cluster")
        click.echo("="*80)

    def _display_github_cicd_instructions(self, token: str, data_repo_url: str):
        """Display GitHub CI/CD configuration instructions"""
        click.echo("\n" + "="*80)
        click.echo("🔧 GITHUB CI/CD CONFIGURATION REQUIRED")
        click.echo("="*80)
        click.echo(f"\n📋 Repository: {data_repo_url}")
        click.echo("\n🔑 ARGO_WORKFLOW_SA_TOKEN:")
        click.echo(f"   {token}")
        click.echo("\n📝 Configuration Steps:")
        click.echo("   1. Navigate to your GitHub repository")
        click.echo("   2. Go to Settings → Security")
        click.echo("   3. Click on 'Secrets and variables' → 'Actions'")
        click.echo("   4. Click 'New repository secret'")
        click.echo("   5. Set the following:")
        click.echo("      • Name: ARGO_WORKFLOW_SA_TOKEN")
        click.echo("      • Secret: [Copy the token above]")
        click.echo("   6. Click 'Add secret'")
        click.echo("\n✅ This token is required for Argo Workflows to authenticate with your Kubernetes cluster")
        click.echo("="*80)

    def _display_generic_cicd_instructions(self, token: str, data_repo_url: str):
        """Display generic CI/CD configuration instructions for other platforms"""
        click.echo("\n" + "="*80)
        click.echo("🔧 CI/CD CONFIGURATION REQUIRED")
        click.echo("="*80)
        click.echo(f"\n📋 Repository: {data_repo_url}")
        click.echo("\n🔑 ARGO_WORKFLOW_SA_TOKEN:")
        click.echo(f"   {token}")
        click.echo("\n📝 Configuration Steps:")
        click.echo("   1. Navigate to your repository settings")
        click.echo("   2. Find the CI/CD or Secrets section")
        click.echo("   3. Add a new secret/variable with:")
        click.echo("      • Key/Name: ARGO_WORKFLOW_SA_TOKEN")
        click.echo("      • Value: [Copy the token above]")
        click.echo("   4. Save the configuration")
        click.echo("\n✅ This token is required for Argo Workflows to authenticate with your Kubernetes cluster")
        click.echo("="*80)

    def _display_argo_workflow_sa_token_instructions(self, token: str | None = None):
        """Display ARGO_WORKFLOW_SA_TOKEN configuration instructions based on git provider"""
        try:
            click.echo("\n" + "="*80)
            click.echo("⚠️  SECURITY NOTICE: SENSITIVE TOKEN DISPLAYED IN TERMINAL ONLY")
            click.echo("="*80)
            click.echo("This token is displayed ONCE in your terminal and is NOT saved to any file.")
            click.echo("Make sure to copy and configure it immediately in your Git repository settings.")
            click.echo("")
            
            if token is None:
                token = self._fetch_argo_workflow_sa_token()
            if not token:
                click.echo("\n⚠️  Could not fetch ARGO_WORKFLOW_SA_TOKEN from Kubernetes cluster")
                click.echo("   Please manually retrieve the token using:")
                click.echo(f"   kubectl get secret {ARGO_SUBMITTER_TOKEN_SECRET} -n data-cicd-workflows -o jsonpath={{.data.token}} | base64 -d")
                return
            
            # Get data repository URL from configuration
            data_repo_url = self.state.config.get('data_repo_url', 'your-data-repository')
            
            # Get git provider from configuration
            git_provider = self.state.config.get('secrets_git_provider', '').lower()
            
            # Display instructions based on git provider
            if git_provider == 'gitlab':
                self._display_gitlab_cicd_instructions(token, data_repo_url)
            elif git_provider == 'github':
                self._display_github_cicd_instructions(token, data_repo_url)
            else:
                self._display_generic_cicd_instructions(token, data_repo_url)
                
        except Exception as e:
            self.log_and_echo(f"Error displaying ARGO_WORKFLOW_SA_TOKEN instructions: {str(e)}", "warning")

    def _collect_finalization_parameters(self) -> dict:
        """Collect parameters needed for deployment finalization"""
        finalization_config = {}
        
        click.echo("\n📁 Deployment Finalization Configuration")
        
        # Git provider - allow reuse or new selection
        if 'secrets_git_provider' in self.state.config:
            default_git_provider = self.state.config['secrets_git_provider']
            click.echo(f"Current Git provider: {default_git_provider}")
            
            git_provider_input = safe_input(
                f"Enter Git provider name (github/gitlab/gitea/bitbucket/fast2dev) for deployment repository (press Enter for {default_git_provider}):",
                default=default_git_provider
            )
            
            # Validate that the input is a valid git provider name, not a URL
            valid_providers = ['github', 'gitlab', 'gitea', 'bitbucket', 'fast2dev']
            if git_provider_input.strip() and git_provider_input not in valid_providers:
                if 'http' in git_provider_input or 'git@' in git_provider_input:
                    click.echo("❌ Error: You entered a repository URL. Please enter a git provider name (github/gitlab/gitea/bitbucket/fast2dev).")
                    click.echo("The repository URL will be asked for in the next step.")
                    return {}
                else:
                    click.echo(f"❌ Error: Invalid git provider '{git_provider_input}'. Valid options: {', '.join(valid_providers)}")
                    return {}
            
            if git_provider_input.strip():
                finalization_config['git_provider'] = git_provider_input
                click.echo(f"✅ Using new Git provider: {finalization_config['git_provider']}")
            else:
                finalization_config['git_provider'] = default_git_provider
                click.echo(f"✅ Using existing Git provider: {finalization_config['git_provider']}")
        else:
            finalization_config['git_provider'] = safe_select(
                "Select Git provider for deployment repository:",
                ['github', 'gitlab', 'gitea', 'bitbucket', 'fast2dev']
            )
        
        # Git access token - allow reuse or new token
        if 'secrets_git_provider_access_token' in self.state.config:
            default_access_token = self.state.config['secrets_git_provider_access_token']
            click.echo("Current Git access token: [configured]")
            
            access_token_input = safe_input_long_credential(
                "Enter Git access token for deployment repository (press Enter to reuse existing):",
            )
            
            if access_token_input.strip():
                finalization_config['git_access_token'] = access_token_input
                click.echo("✅ Using new Git access token")
            else:
                finalization_config['git_access_token'] = default_access_token
                click.echo("✅ Using existing Git access token from secrets configuration")
        else:
            finalization_config['git_access_token'] = safe_input_long_credential(
                "Enter Git access token for deployment repository:",
            )
        
        # Git repository URL (always ask for this as it's specific to deployment files)
        if 'finalization_git_repo_url' not in self.state.config:
            finalization_config['git_repo_url'] = safe_input(
                "Enter Git repository URL for deployment files:",
                validate=lambda text: len(text) > 0 and ('http' in text or 'git@' in text)
            )
            self.state.config['finalization_git_repo_url'] = finalization_config['git_repo_url']
        else:
            default_repo_url = self.state.config['finalization_git_repo_url']
            click.echo(f"Current repository URL: {default_repo_url}")
            
            repo_url_input = safe_input(
                "Enter Git repository URL for deployment files (press Enter to reuse existing):",
                default=default_repo_url
            )
            
            if repo_url_input.strip():
                finalization_config['git_repo_url'] = repo_url_input
                self.state.config['finalization_git_repo_url'] = repo_url_input
                click.echo("✅ Using new repository URL")
            else:
                finalization_config['git_repo_url'] = default_repo_url
                click.echo("✅ Using existing repository URL")
        
        # Use existing configuration
        finalization_config['customer'] = self.state.config['customer']
        finalization_config['cloud_provider'] = self.state.config['cloud_provider']
        finalization_config['kube_config_path'] = self.state.kubeconfig_path
        
        # Map fast2dev to gitlab for InfrastructureDeploymentOperator compatibility
        if finalization_config['git_provider'] == 'fast2dev':
            finalization_config['git_provider'] = 'gitlab'
            click.echo("ℹ️  Mapping 'fast2dev' to 'gitlab' for deployment finalization")
        
        # Display finalization configuration
        click.echo("\n📋 Finalization Configuration:")
        click.echo(f"  Customer: {finalization_config['customer']}")
        click.echo(f"  Cloud Provider: {finalization_config['cloud_provider']}")
        click.echo(f"  Git Provider: {finalization_config['git_provider']}")
        click.echo(f"  Repository URL: {finalization_config['git_repo_url']}")
        click.echo(f"  Access Token: {'✅ Configured' if finalization_config.get('git_access_token') else '❌ Not configured'}")
        click.echo(f"  Kubeconfig: {finalization_config['kube_config_path']}")
        
        # Confirm finalization
        if safe_select("Proceed with deployment finalization?", ['Yes', 'No']) == 'No':
            click.echo("❌ Deployment finalization cancelled")
            return {}
        
        return finalization_config

    def phase_6_finalize(self) -> bool:
        """Phase 6: Finalize Deployment"""
        click.echo("\n✨ PHASE 6: Finalize Deployment")

        if self.dry_run:
            click.echo("[GENERATE-ONLY] Skipped: this phase encrypts the files of a deployed platform,")
            click.echo("               pushes them to the deployment repository and removes the local copies.")
            return True

        if self.state.deployment_finalized:
            click.echo("✅ Deployment already finalized")
            return True

        # Check if we have the required configuration
        if not self.state.config:
            click.echo("❌ No configuration found. Please run Phase 1 first.")
            return False

        if not self.state.infrastructure_deployed:
            click.echo("❌ Infrastructure not deployed. Please run Phase 1 first.")
            return False

        if not self.state.secrets_generated:
            click.echo("❌ Secrets not generated. Please run Phase 2 first.")
            return False

        if not self.state.repositories_configured:
            click.echo("❌ Repositories not configured. Please run Phase 3 first.")
            return False

        if not self.state.infra_services_deployed:
            click.echo("❌ Infrastructure services not deployed. Please run Phase 4 first.")
            return False

        if not self.state.data_services_deployed:
            click.echo("❌ Data services not deployed. Please run Phase 5 first.")
            return False

        # Collect finalization parameters
        finalization_config = self._collect_finalization_parameters()
        
        if not finalization_config:
            return False
        
        try:
            # Import the infrastructure deployment operator
            from utils.infrastructure_deployment_operator import InfrastructureDeploymentOperator
            
            # Get terraform_state from configuration
            terraform_state = self.state.config.get('gcp_terraform_state', 'remote')
            
            # Create infrastructure deployment operator instance
            deployment_operator = InfrastructureDeploymentOperator(
                customer=finalization_config['customer'],
                cloud_provider=finalization_config['cloud_provider'],
                terraform_state=terraform_state,
                git_provider=finalization_config['git_provider'],
                git_repo_url=finalization_config['git_repo_url'],
                kube_config_path=finalization_config['kube_config_path'],
                git_access_token=finalization_config['git_access_token'],
                dry_run=self.dry_run,
                state_file=getattr(self.state, 'path', None),
                bi_tool=self._bi_platform() or None,
            )

            argo_token = self._fetch_argo_workflow_sa_token() or ""

            # Execute deployment finalization
            click.echo("🚀 Finalizing deployment and saving files to repository...")
            result = deployment_operator.collect_and_store_infrastructure()
            
            if result.get('status') == 'success':
                click.echo("✅ Deployment finalized successfully")
                for message in result.get('messages', []):
                    click.echo(f"  - {message}")
                click.echo("")
                click.echo("🔑 The deployment repository is encrypted. The key is stored in this cluster's Vault")
                click.echo(f"   and copied to {deployment_operator.local_key_path()}.")
                click.echo("   Move that copy to a password manager: without it the repository cannot be")
                click.echo("   decrypted if the cluster is lost. Restore on any machine with:")
                click.echo(f"   f2dev restore {finalization_config['git_repo_url']} --key-file <key file>")
                
                self._display_argo_workflow_sa_token_instructions(argo_token)
                
                kc = self.state.kubeconfig_path
                if kc and Path(kc).exists():
                    from cli.health_report import print_report
                    try:
                        print_report(kc, EnvironmentDestroyer.CUSTOM_NAMESPACES, click.echo)
                    except Exception as e:  # noqa: BLE001 - the report must never fail the deploy
                        click.echo(f"⚠️  Health report unavailable: {e}")

                # Display final deployment summary
                click.echo("\n🎉 DEPLOYMENT COMPLETED SUCCESSFULLY!")
                click.echo("=" * 60)
                click.echo(f"Customer: {self.state.config['customer']}")
                click.echo(f"Domain: {self.state.config['domain_name']}")
                click.echo(f"Cloud Provider: {self.state.config['cloud_provider']}")
                click.echo(f"Terraform State: {terraform_state}")
                click.echo(f"Repository: {finalization_config['git_repo_url']}")
                click.echo("")
                click.echo("📋 Deployed Services:")
                
                # Infrastructure services
                infra_services = self.state.deployed_services.get("infrastructure_services", {})
                if infra_services:
                    click.echo("  🔧 Infrastructure Services:")
                    for service_file, service_info in infra_services.items():
                        if service_info.get('deployed'):
                            service_name = service_info.get('deployment_info', {}).get('service_name', service_file)
                            click.echo(f"    ✅ {service_name}")
                
                # Data services
                data_services = self.state.deployed_services.get("data_services", {})
                if data_services:
                    click.echo("  📊 Data Services:")
                    for service_file, service_info in data_services.items():
                        if service_info.get('deployed'):
                            service_name = service_info.get('deployment_info', {}).get('service_name', service_file)
                            click.echo(f"    ✅ {service_name}")
                
                click.echo("")
                click.echo("🔗 Access Information:")
                click.echo(f"  - IDP Console: https://login.{self.state.config['customer']}.{self.state.config['domain_name']}")
                click.echo(f"  - Fast2.Dev Platform: https://{self.state.config['customer']}.{self.state.config['domain_name']}")
                click.echo("")
                click.echo("📁 Deployment files have been saved to the specified Git repository.")
                self._display_backup_notice()
                
                # Add encryption key information
                if hasattr(deployment_operator, 'encryption_key'):
                    click.echo("")
                    click.echo("🔐 ENCRYPTION KEY")
                    click.echo("=" * 40)
                    click.echo("⚠️  IMPORTANT: Save this encryption key securely!")
                    click.echo("   Deployment files in the repository are encrypted for security.")
                    click.echo("   You will need this key to decrypt the files later.")
                    click.echo("")
                    click.echo(f"Generated encryption key: {deployment_operator.encryption_key}")
                    click.echo("")
                    click.echo("💡 Tip: Store this key in a secure password manager or vault.")
                    click.echo("=" * 40)
                
                click.echo("=" * 60)
                
                self.state.deployment_finalized = True
                self.state.save_state()
                return True
            else:
                click.echo(f"❌ Deployment finalization failed: {result.get('error', 'Unknown error occurred')}")
                return False

        except Exception as e:
            click.echo(f"❌ Error finalizing deployment: {str(e)}")
            return False

    def run_phase(self, phase: int) -> bool:
        """Run a specific phase"""
        phases = {
            1: ("Infrastructure Deployment", self.phase_1_infrastructure),
            2: ("Generate Platform Secrets", self.phase_2_secrets),
            3: ("Configure Repositories", self.phase_3_repositories),
            4: ("Deploy Infrastructure Services", self.phase_4_infra_services),
            5: ("Deploy Data Services", self.phase_5_data_services),
            6: ("Finalize Deployment", self.phase_6_finalize)
        }

        if phase not in phases:
            click.echo(f"❌ Invalid phase number. Must be between 1 and {len(phases)}", err=True)
            return False

        phase_name, phase_func = phases[phase]
        click.echo(f"\n📍 Running Phase {phase}: {phase_name}...")

        if self.dry_run and not self._assume_earlier_phases(phase):
            return False

        if phase in (4, 5) and not self.dry_run:
            from cli.command_record import CommandRecorder
            with CommandRecorder():
                succeeded = phase_func()
        else:
            succeeded = phase_func()

        if succeeded:
            click.echo(f"✅ Phase {phase} completed successfully: {phase_name}")

            phase_flags = {
                1: "infrastructure_deployed",
                2: "secrets_generated",
                3: "repositories_configured",
                4: "infra_services_deployed",
                5: "data_services_deployed",
                6: "deployment_finalized",
            }
            phase_flag = phase_flags[phase]
            customer = self.state.config.get("customer")
            if customer and not self.dry_run:
                try:
                    mark_phase_used(customer, phase_flag)
                    if phase_flag == "deployment_finalized":
                        removed = cleanup_customer_secrets(customer, everything=True)
                        for p in removed:
                            click.echo(f"🧹 cleaned secrets file: {p}")
                except Exception as exc:
                    click.echo(f"⚠️ could not update secrets manifest: {exc}")

            return True
        else:
            click.echo(f"❌ Phase {phase} failed: {phase_name}", err=True)
            return False

    def _assume_earlier_phases(self, phase: int) -> bool:
        """Generate-only never deploys, so a later phase can run once the secrets file exists."""
        customer = self.state.config.get("customer")
        if phase > 2 and not (customer and vault_structure_path(customer).exists()):
            click.echo("❌ No generated secrets file yet; run phase 2 with --generate-only first")
            return False
        for flag in DeploymentState.PHASE_FLAGS[:phase - 1]:
            setattr(self.state, flag, True)
        if phase > 1:
            self.state.kubeconfig_path = str(PLACEHOLDER_KUBECONFIG)
        return True

    def run_all_phases(self) -> bool:
        """Run all phases in sequence.

        If ``state.config['deployment_mode'] == 'phased'``, pause
        between phases and let the user choose to run / skip / abort.
        Otherwise run them all end-to-end.
        """
        click.echo("\n🚀 Starting complete deployment process...")

        # Default to 'auto' if not set (back-compat with state files
        # from before the question existed).
        mode = self.state.config.get("deployment_mode", "auto")
        click.echo(f"   Mode: {mode}")

        # Human-readable phase names. The phased prompt shows the
        # user what each phase actually does (1..6) so they don't
        # have to know the internals to answer "yes / skip".
        phase_names = {
            1: ("Infrastructure",    "terraform / infrastructure (GCP/AWS/Azure/on-prem)"),
            2: ("Generate Secrets",  "Vault + External Secrets + SSH keys for git"),
            3: ("Configure Repos",   "data platform repos (DAG + dbt) — clone, scaffold, push"),
            4: ("Infra Services",    "10 services (cert-manager, external-dns, traefik, StackGres, ...)"),
            5: ("Data Services",     "data plane (Airflow, dbt, Superset, ...)"),
            6: ("Finalize",          "save deployment files to the data repo"),
        }
        # Map phase number → DeploymentState flag. Phases whose flag
        # is already True are shown as "done" and NOT re-prompted.
        phase_done_flag = {
            1: "infrastructure_deployed",
            2: "secrets_generated",
            3: "repositories_configured",
            4: "infra_services_deployed",
            5: "data_services_deployed",
            6: "deployment_finalized",
        }
        for phase in range(1, 7):
            name, desc = phase_names.get(phase, ("", ""))
            already_done = bool(
                getattr(self.state, phase_done_flag[phase], False)
            )
            if mode == "phased":
                if already_done:
                    # Phase is already complete per state — show
                    # status, no prompt, no re-run.
                    click.echo(
                        f"\n   ✅ Phase {phase}: {name} — already done, skipping"
                    )
                    continue
                # Phased mode: pause before each phase so the user can
                # troubleshoot step-by-step. Default to "Skip" (so the
                # user must actively say "Yes" to run a phase) and
                # "Abort" stops the whole deployment, not just this phase.
                click.echo(f"\n   📋 Phase {phase}: {name} — {desc}")
                ans = safe_select(
                    f"   Run phase {phase} ({name})?",
                    ["Skip", "Yes", "Abort"],
                    default="Yes",
                )
                if ans == "Abort":
                    click.echo("❌ Deployment aborted by user.")
                    return False
                if ans != "Yes":
                    continue
            if not self.run_phase(phase):
                return False

        click.echo("\n✨ All phases completed successfully!")
        self._print_unfilled_secrets()
        return True


    # Helm release name -> infra service file. Used to rebuild state from
    # the cluster when the state file missed a successful deploy.
    _INFRA_RELEASES = {
        "secret-operator": "1.0_secret_operator",
        "vault": "1.0_secret_operator",
        "cert-manager": "2.0_cert_manager",
        "external-dns": "3.0_external_dns",
        "traefik-ingress": "4.0_traefik_lb",
        "stackgres-postgresql-operator": "5.0_stackgres_postgresql",
        "prometheus": "6.0_services_metrics",
        "monitoring": "7.0_services_monitoring",
        "k8s-cleanup": "8.0_cluster_cleaner",
        "idp-sso-manager": "9.0_idp_sso_manager",
        "pvc-autoscaler": "10.0_cluster_pvc_autoscaller",
    }

    _DATA_RELEASES = {
        "fast2dev-cicd-trigger-runner": "1.0_cicd_workload_runner",
        "object-storage": "2.0_object_storage_operator",
        "loki": "2.5_services_logs",
        "data-cicd-workflows": "3.0_data_cicd_workflows",
        "data-replication": "4.0_data_replication",
        "data-streaming": "4.5_data_streaming",
        "data-orchestration": "5.0_data_orchestration",
        "data-modeling-hub": "6.0_data_modeling",
        "data-governance": "7.0_data_governance",
        "data-analysis-hub": "8.0_data_analysis",
        "data-mcp-hub": "13.0_data_mcp_hub",
    }

    def _data_release_service(self, name: str):
        if name in self._DATA_RELEASES:
            return self._DATA_RELEASES[name]
        if name.endswith("-control-plane") and name.startswith("fast2dev-"):
            return "12.0_control_plane"
        return None

    def _reconcile_secret_operator_state(self) -> None:
        """Record infra services whose helm release is already deployed on the
        cluster but missing from state (e.g. after an aborted phase)."""
        kubeconfig = self.state.kubeconfig_path
        if not kubeconfig or not Path(kubeconfig).exists():
            return
        try:
            result = subprocess.run(
                ["helm", "list", "-A", "--deployed", "--kubeconfig", kubeconfig, "-o", "json"],
                capture_output=True, text=True, timeout=20,
            )
        except (OSError, subprocess.TimeoutExpired):
            return
        if result.returncode != 0:
            return
        try:
            releases = json.loads(result.stdout or "[]")
        except json.JSONDecodeError:
            return
        changed = False
        for rel in releases:
            if not isinstance(rel, dict) or rel.get("status") != "deployed":
                continue
            name = rel.get("name") or ""
            if name == "data-streaming" and "streaming_enabled" not in self.state.config:
                self.state.config["streaming_enabled"] = True
                changed = True
            group, service_file = "infrastructure_services", self._INFRA_RELEASES.get(name)
            if not service_file:
                group, service_file = "data_services", self._data_release_service(name)
            if (not service_file or self.state.is_service_deployed(group, service_file)
                    or self.state.is_service_failed(group, service_file)):
                continue
            self.state.mark_service_deployed(group, service_file, {
                "deployment_result": f"Reconciled from existing cluster release {rel.get('namespace')}/{rel.get('name')}",
                "reconciled": True,
            })
            changed = True
        if changed:
            self.state.save_state()

    def show_deployment_status(self):
        """Show detailed deployment status including individual services"""
        self._reconcile_secret_operator_state()
        click.echo("\n📋 Detailed Deployment Status:")
        click.echo(f"  Customer: {self.state.config.get('customer', 'Not set')}")
        click.echo(f"  Email: {self.state.config.get('user_email', 'Not set')}")
        click.echo(f"  Cloud Provider: {self.state.config.get('cloud_provider', 'Not set')}")
        click.echo(f"  Domain: {self.state.config.get('domain_name', 'Not set')}")
        click.echo(f"  Terraform State: {self.state.config.get('gcp_terraform_state', 'Not set')}")
        click.echo(f"  Infrastructure Deployed: {'✅' if self.state.infrastructure_deployed else '❌'}")
        click.echo(f"  Secrets Generated: {'✅' if self.state.secrets_generated else '❌'}")
        click.echo(f"  Repositories Configured: {'✅' if self.state.repositories_configured else '❌'}")
        click.echo(f"  Infra Services Deployed: {'✅' if self.state.infra_services_deployed else '❌'}")
        click.echo(f"  Data Services Deployed: {'✅' if self.state.data_services_deployed else '❌'}")
        click.echo(f"  Deployment Finalized: {'✅' if self.state.deployment_finalized else '❌'}")
        
        # Show individual infrastructure services status
        if self.state.deployed_services.get("infrastructure_services"):
            click.echo("\n🔧 Infrastructure Services Status:")
            services_to_check = [
                ("Secret Operator", "1.0_secret_operator"),
                ("Cert Manager", "2.0_cert_manager"),
                ("External DNS", "3.0_external_dns"),
                ("Traefik Load Balancer", "4.0_traefik_lb"),
                ("StackGres PostgreSQL", "5.0_stackgres_postgresql"),
                ("Services Metrics", "6.0_services_metrics"),
                ("Services Monitoring", "7.0_services_monitoring"),
                ("Cluster Cleaner", "8.0_cluster_cleaner"),
                ("IDP SSO Manager", "9.0_idp_sso_manager"),
                ("Cluster PVC Autoscaler", "10.0_cluster_pvc_autoscaller")
            ]
            
            for service_name, service_file in services_to_check:
                if self.state.is_service_deployed("infrastructure_services", service_file):
                    deployment_info = self.state.deployed_services["infrastructure_services"].get(service_file, {})
                    deployed_at = deployment_info.get('deployed_at', 'Unknown')
                    click.echo(f"    {service_name}: ✅ (deployed at {deployed_at})")
                else:
                    click.echo(f"    {service_name}: ❌")
        
        # Display Keycloak configuration information if available
        self._display_keycloak_configuration_info()

    def show_configuration_summary(self):
        """Show a comprehensive configuration summary for user setup"""
        click.echo("\n📋 DEPLOYMENT CONFIGURATION SUMMARY")
        click.echo("=" * 60)
        
        # Basic configuration
        click.echo("🔧 Basic Configuration:")
        click.echo(f"  Customer: {self.state.config.get('customer', 'Not set')}")
        click.echo(f"  Domain: {self.state.config.get('domain_name', 'Not set')}")
        click.echo(f"  Cloud Provider: {self.state.config.get('cloud_provider', 'Not set')}")
        click.echo(f"  Environment: {self.state.config.get('platform_environment', 'Not set')}")
        click.echo(f"  Region: {self.state.config.get('project_region', 'Not set')}")
        click.echo(f"  Project ID: {self.state.config.get('gcp_project_id', 'Not set')}")
        click.echo(f"  Terraform State: {self.state.config.get('gcp_terraform_state', 'Not set')}")
        click.echo("")
        
        # Infrastructure information
        if self.state.infrastructure_deployed:
            click.echo("🏗️ Infrastructure Information:")
            click.echo(f"  Kubeconfig: {self.state.kubeconfig_path or 'Not configured'}")
            click.echo(f"  External IP: {self.state.config.get('infra_external_ip', 'Not set')}")
            # Display whitelisted IPs properly (handle both lists and strings)
            whitelisted_ips = self.state.config.get('infra_whitelisted_ips', 'Not set')
            if isinstance(whitelisted_ips, list):
                click.echo(f"  Whitelisted IPs: {', '.join(whitelisted_ips)}")
            else:
                click.echo(f"  Whitelisted IPs: {whitelisted_ips}")
            click.echo("")
        
        # Repository information
        if self.state.repositories_configured:
            click.echo("📚 Repository Configuration:")
            click.echo(f"  Git Provider: {self.state.config.get('secrets_git_provider', 'Not set')}")
            click.echo(f"  DAG Repository: {self.state.config.get('secrets_dag_repo_url', 'Not set')}")
            click.echo(f"  Data Repository: {self.state.config.get('secrets_data_repo_url', 'Not set')}")
            click.echo("")
        
        # Platform configuration
        click.echo("🎯 Platform Configuration:")
        click.echo(f"  Data Analysis Platform: {self.state.config.get('secrets_data_analysis_platform', 'Not set')}")
        click.echo(f"  Data Warehouse Platform: {self.state.config.get('secrets_data_warehouse_platform', 'Not set')}")
        click.echo(f"  Orchestrator Platform: {self.state.config.get('secrets_orchestrator_platform', 'Not set')}")
        click.echo("")
        
        # Display Keycloak configuration
        self._display_keycloak_configuration_info(show_password=True)
        
        click.echo("=" * 60)

    def _show_keycloak_setup_help(self):
        """Show detailed help for Keycloak setup"""
        click.echo("\n🔐 KEYCLOAK SETUP HELP")
        click.echo("=" * 50)
        
        # Extract credentials
        idp_service = self.state.deployed_services.get("infrastructure_services", {}).get("9.0_idp_sso_manager")
        if idp_service and idp_service.get('deployed'):
            deployment_result = idp_service.get('deployment_info', {}).get('deployment_result', '')
            credentials = self._extract_keycloak_credentials(deployment_result)
            
            if credentials:
                customer = self.state.config.get('customer', 'unknown')
                domain = self.state.config.get('domain_name', 'unknown')
                realm_file_path = f"charts/infra_services_charts/idp_sso_manager/{customer}_realm.json"
                
                click.echo("📋 Keycloak Access Information:")
                click.echo(f"  Admin Console URL: https://login.{customer}.{domain}")
                click.echo(f"  Username: {credentials.get('username', 'Not available')}")
                click.echo(f"  Password: {credentials.get('password', 'Not available')}")
                click.echo("")
                
                click.echo("📁 Platform Realm:")
                click.echo(f"  Realm: {customer} (imported automatically when Keycloak starts)")
                admin = self._platform_admin_info()
                if admin:
                    click.echo(f"  Platform administrator: {admin.get('username')}")
                    click.echo(f"  Temporary password: {admin.get('password')}")
                    click.echo("  The password must be changed at first sign-in.")
                click.echo("")
                
                click.echo("🔧 If the realm is missing:")
                click.echo("  1. Check the Keycloak pod log for the realm import result")
                click.echo(f"  2. Check that Secret idp-sso-manager-realm exists in namespace sso-keycloak (rendered file: {realm_file_path})")
                click.echo("  3. Run Phase 4 again for the IDP SSO Manager, then Phase 5")
                click.echo("")
                
                click.echo("⚠️ Important Notes:")
                click.echo("  - Keep the credentials secure")
                click.echo("  - Data services require the platform realm")
                click.echo("  - You can run 'f2dev config' anytime to see this information")
        
        click.echo("=" * 50)

    def _collect_data_services_parameters(self) -> dict:
        """Collect parameters needed for data services deployment"""
        data_config = {}
        
        click.echo("\n📊 Data Services Configuration")
        
        # Use project ID from infrastructure
        if self.state.config.get('gcp_project_id'):
            data_config['project_id'] = self.state.config['gcp_project_id']
        else:
            data_config['project_id'] = f"fast2dev-{self.state.config['customer']}"
        
        # Display current configuration
        click.echo("📋 Data Services Configuration:")
        click.echo(f"  Customer: {self.state.config['customer']}")
        click.echo(f"  Domain: {self.state.config['domain_name']}")
        click.echo(f"  Cloud Provider: {self.state.config['cloud_provider']}")
        click.echo(f"  Project ID: {data_config['project_id']}")
        click.echo(f"  Region: {self.state.config['project_region']}")
        click.echo(f"  Kubeconfig: {self.state.kubeconfig_path or 'Not configured'}")
        
        # Collect additional parameters for specific services
        click.echo("\n📋 Collecting additional parameters for data services...")
        
        # Git provider and token for CICD Workload Runner
        # Use existing values from secrets configuration if available
        if 'data_git_provider' not in self.state.config or not self.state.config['data_git_provider']:
            # Try to use from secrets configuration
            if 'secrets_git_provider' in self.state.config:
                data_config['git_provider'] = self.state.config['secrets_git_provider']
                self.state.config['data_git_provider'] = data_config['git_provider']
                click.echo(f"✅ Using Git provider from secrets: {data_config['git_provider']}")
            else:
                data_config['git_provider'] = safe_select(
                    "Select Git provider for CICD:",
                    ['github', 'gitlab', 'gitea', 'bitbucket', 'fast2dev']
                )
                self.state.config['data_git_provider'] = data_config['git_provider']
        else:
            data_config['git_provider'] = self.state.config['data_git_provider']
        
        if 'data_git_runner_token' not in self.state.config:
            # Try to reuse from secrets configuration
            if 'secrets_git_provider_access_token' in self.state.config:
                default_runner_token = self.state.config['secrets_git_provider_access_token']
                click.echo("Current Git runner token: [configured]")
                
                runner_token_input = safe_input_long_credential(
                    "Enter Git runner access token for CICD (press Enter to reuse from secrets):",
                )
                
                if runner_token_input.strip():
                    data_config['git_runner_access_token'] = runner_token_input
                    self.state.config['data_git_runner_token'] = runner_token_input
                    click.echo("✅ Using new Git runner token")
                else:
                    data_config['git_runner_access_token'] = default_runner_token
                    self.state.config['data_git_runner_token'] = default_runner_token
                    click.echo("✅ Using Git runner token from secrets configuration")
            else:
                data_config['git_runner_access_token'] = safe_input_long_credential(
                    "Enter Git runner access token for CICD:",
                )
                self.state.config['data_git_runner_token'] = data_config['git_runner_access_token']
        else:
            data_config['git_runner_access_token'] = self.state.config['data_git_runner_token']
        
        # Data replication destination type
        if 'data_replication_destination_type' not in self.state.config or not self.state.config['data_replication_destination_type']:
            # Try to use from secrets configuration
            if 'secrets_data_warehouse_platform' in self.state.config:
                data_config['data_replication_default_destination_type'] = self.state.config['secrets_data_warehouse_platform']
                self.state.config['data_replication_destination_type'] = data_config['data_replication_default_destination_type']
                click.echo(f"✅ Using data replication destination from secrets: {data_config['data_replication_default_destination_type']}")
            else:
                data_config['data_replication_default_destination_type'] = safe_select(
                    "Select default data replication destination:",
                    ['bigquery', 'snowflake', 'redshift', 'motherduck']
                )
                self.state.config['data_replication_destination_type'] = data_config['data_replication_default_destination_type']
        else:
            data_config['data_replication_default_destination_type'] = self.state.config['data_replication_destination_type']
        
        # BI system for data analysis
        if 'data_bi_system' not in self.state.config or not self.state.config['data_bi_system']:
            # Try to use from secrets configuration
            if 'secrets_data_analysis_platform' in self.state.config:
                data_config['bi_system'] = self.state.config['secrets_data_analysis_platform']
                self.state.config['data_bi_system'] = data_config['bi_system']
                click.echo(f"✅ Using BI system from secrets: {data_config['bi_system']}")
            else:
                data_config['bi_system'] = safe_select(
                    "Select BI system for data analysis (none = external BI):",
                    list(self.BI_CHOICES)
                )
                self.state.config['data_bi_system'] = data_config['bi_system']
        else:
            data_config['bi_system'] = self.state.config['data_bi_system']

        self._collect_finops_config(data_config)
        self._collect_streaming_config(data_config)

        # Data governance parameters - vault token
        if self.dry_run:
            data_config['vault_secrets'] = ""
            click.echo("[GENERATE-ONLY] The Vault token is created by Vault on first start; a real deployment reads it from the cluster")
        elif 'data_governance_vault_secrets' not in self.state.config or not self.state.config['data_governance_vault_secrets']:
            if self.non_interactive:
                # In non-interactive mode, automatically try to retrieve from Kubernetes
                click.echo("🤖 Non-interactive mode: Attempting to retrieve vault token from Kubernetes...")
                vault_token = self._get_vault_token_from_k8s()
                if vault_token:
                    data_config['vault_secrets'] = vault_token
                    self.state.config['data_governance_vault_secrets'] = vault_token
                    click.echo("✅ Vault token retrieved successfully from Kubernetes")
                else:
                    click.echo("⚠️ Failed to retrieve vault token from Kubernetes. Data Governance may not work correctly.")
                    data_config['vault_secrets'] = ""
            else:
                data_config['vault_secrets'] = self._collect_vault_token()
                self.state.config['data_governance_vault_secrets'] = data_config['vault_secrets']
        else:
            data_config['vault_secrets'] = self.state.config['data_governance_vault_secrets']
        
        # Object storage (RustFS) — only the storage class is asked. The root
        # access key is hardcoded ("storage-root-admin") and the root
        # secret key is auto-generated by the secret provisioning flow
        # in utils/customer_secret_manager_operations.py (RUSTFS_SECRET_KEY
        # placeholder is "random" -> generate_secure_password()). The
        # per-pod size is hardcoded to 10Gi in the chart template.
        pending_object_storage = (
            not self.state.is_service_deployed("data_services", "2.0_object_storage_operator")
        )
        if pending_object_storage:
            if not self.state.config.get('object_storage_class'):
                # Cloud defaults match the StorageClass the object-storage
                # chart creates itself (extraManifests); self-managed must
                # pre-provision one.
                _sc_default = {
                    "gcp": "standard-rwo-xfs",
                    "aws": "gp3-xfs",
                    "azure": "managed-csi-premium",
                }.get(self.state.config.get("cloud_provider"), "standard-xfs")
                data_config['object_storage_class'] = safe_input(
                    "Enter RustFS Storage Class:",
                    default=_sc_default,
                )
                self.state.config['object_storage_class'] = data_config['object_storage_class']
        if self.state.config.get('object_storage_class'):
            data_config['object_storage_class'] = self.state.config['object_storage_class']

            # RUSTFS_SECRET_KEY is written to the customer vault by the
            # secret provisioning flow (the "random" placeholder in
            # customer_vault_structure.json triggers
            # generate_secure_password()); nothing to do here.

        # Display final configuration
        click.echo("\n📋 Final Data Services Configuration:")
        click.echo(f"  Customer: {self.state.config['customer']}")
        click.echo(f"  Domain: {self.state.config['domain_name']}")
        click.echo(f"  Cloud Provider: {self.state.config['cloud_provider']}")
        click.echo(f"  Project ID: {data_config['project_id']}")
        click.echo(f"  Region: {self.state.config['project_region']}")
        click.echo(f"  Kubeconfig: {self.state.kubeconfig_path or 'Not configured'}")
        click.echo(f"  Git Provider: {data_config['git_provider']}")
        click.echo(f"  Git Runner Token: {'✅ Configured' if data_config.get('git_runner_access_token') else '❌ Not configured'}")
        click.echo(f"  Data Replication Destination: {data_config['data_replication_default_destination_type']}")
        click.echo(f"  BI System: {data_config['bi_system']}")
        click.echo(f"  Vault Token: {'✅ Configured' if data_config.get('vault_secrets') else '❌ Not configured'}")
        if pending_object_storage:
            click.echo(f"  RustFS Storage Class: {data_config.get('object_storage_class', 'NOT SET')}")

        # Confirm deployment
        if safe_select("Proceed with data services deployment?", ['Yes', 'No']) == 'No':
            click.echo("❌ Data services deployment cancelled")
            return {}
        
        return data_config

    BI_CHOICES = ('superset', 'lightdash', 'metabase', 'none')

    def _bi_platform(self) -> str:
        """BI tool of this install. data_services.bi_system overrides secrets.data_analysis_platform."""
        chosen = (self.state.config.get('data_bi_system') or '').strip().lower()
        secrets = (self.state.config.get('secrets_data_analysis_platform') or '').strip().lower()
        if chosen and secrets and chosen != secrets and not getattr(self, '_bi_mismatch_reported', False):
            self._bi_mismatch_reported = True
            click.echo(f"⚠️ data_services.bi_system is '{chosen}' but secrets.data_analysis_platform is '{secrets}'; "
                       f"using '{chosen}'. Set both to the same value.")
        return chosen or secrets

    def _bi_enabled(self) -> bool:
        return self._bi_platform() != 'none'

    FINOPS_KEYS = (
        'finops_enabled',
        'finops_output_project',
        'finops_report_time_zone',
        'finops_schedule',
        'finops_per_billed_tb_price',
        'finops_billing_export_enabled',
        'finops_billing_export_project',
        'finops_billing_export_dataset',
        'finops_billing_export_table',
        'finops_billing_export_project_ids',
        'finops_audit_logs_enabled',
        'finops_audit_logs_project',
        'finops_audit_logs_dataset',
        'finops_audit_logs_table',
    )

    def _load_streaming_sa_key(self) -> str:
        """Base64 key of the dedicated data-streaming service account, when the infrastructure created one."""
        key = self.state.config.get('secrets_data_streaming_sa_json')
        if key:
            return key
        path = "terraform/google_cloud/terragrunt/bi-platform/18-data_streaming_sa/sa_key.txt"
        if self.state.config.get('cloud_provider') == 'gcp' and os.path.exists(path):
            with open(path, 'r') as f:
                key = f.read().strip()
            self.state.config['secrets_data_streaming_sa_json'] = key
            return key
        return ""

    STREAMING_SIZES = {
        'small': {'worker_replicas': 1, 'worker_heap': '2g', 'worker_memory_request': '3Gi', 'worker_memory_limit': '4Gi'},
        'medium': {'worker_replicas': 2, 'worker_heap': '4g', 'worker_memory_request': '5Gi', 'worker_memory_limit': '6Gi'},
        'large': {'worker_replicas': 3, 'worker_heap': '8g', 'worker_memory_request': '10Gi', 'worker_memory_limit': '12Gi'},
    }

    def _collect_streaming_config(self, data_config: dict) -> None:
        """Data streaming engine (SeaTunnel). Asked once, stored in state."""
        cfg = self.state.config
        if 'streaming_enabled' not in cfg:
            if self.non_interactive:
                cfg['streaming_enabled'] = False
            else:
                click.echo("\n🌊 Data streaming engine (Apache SeaTunnel, CDC from databases into the warehouse)")
                cfg['streaming_enabled'] = safe_select(
                    "Is a streaming engine needed for this data platform environment?", ['no', 'yes']
                ) == 'yes'
                if cfg['streaming_enabled']:
                    choice = safe_select(
                        "Streaming engine size (workers x memory):",
                        ['environment default', 'small', 'medium', 'large'],
                        default='environment default',
                    )
                    if choice in self.STREAMING_SIZES:
                        cfg['streaming_size'] = choice
            self.state.save_state()
        data_config['streaming_enabled'] = bool(cfg.get('streaming_enabled'))
        data_config['streaming_size'] = cfg.get('streaming_size')

    def _finops_dbt_sa_email(self) -> str:
        project = self.state.config.get('gcp_project_id') or f"fast2dev-{self.state.config['customer']}"
        return f"dbt-sa@{project}.iam.gserviceaccount.com"

    def _collect_finops_config(self, data_config: dict) -> None:
        """BigQuery FinOps statistics (/stats). Asked once, stored in state."""
        cfg = self.state.config
        if cfg.get('data_replication_destination_type') != 'bigquery':
            cfg['finops_enabled'] = False
        elif 'finops_enabled' not in cfg:
            if self.non_interactive:
                cfg['finops_enabled'] = False
            else:
                click.echo("\n📊 BigQuery FinOps statistics (/stats page)")
                cfg['finops_enabled'] = safe_select(
                    "Enable BigQuery FinOps statistics?", ['yes', 'no'], default='no'
                ) == 'yes'
                if cfg['finops_enabled']:
                    cfg['finops_output_project'] = safe_input(
                        "BigQuery project to store the FinOps marts in (jobs and storage are read from this project's region):",
                        default=cfg.get('secrets_bigquery_project_id') or cfg.get('gcp_project_id') or "",
                    )
                    cfg['finops_report_time_zone'] = safe_input(
                        "Report time zone (IANA name, shown next to Billing (Pacific)):",
                        default="UTC",
                    )
                    cfg['finops_schedule'] = safe_input(
                        "Refresh schedule (cron, cluster time; default daily at 03:15):",
                        default="15 3 * * *",
                    )
                    cfg['finops_per_billed_tb_price'] = safe_input(
                        "On-demand query price per TB billed (USD list price is 6.25):",
                        default="6.25",
                    )
                    cfg['finops_billing_export_enabled'] = safe_select(
                        "Is the Cloud Billing detailed (resource-level) export to BigQuery available?",
                        ['yes', 'no'],
                    ) == 'yes'
                    if cfg['finops_billing_export_enabled']:
                        cfg['finops_billing_export_project'] = safe_input("Billing export project ID:")
                        cfg['finops_billing_export_dataset'] = safe_input("Billing export dataset:")
                        cfg['finops_billing_export_table'] = safe_input(
                            "Billing export table (gcp_billing_export_resource_v1_...):"
                        )
                        cfg['finops_billing_export_project_ids'] = safe_input(
                            "Projects to take from the billing export (comma-separated):",
                            default=cfg.get('finops_output_project') or "",
                        )
                    cfg['finops_audit_logs_enabled'] = safe_select(
                        "Is a BigQuery audit-log sink (cloudaudit_googleapis_com_data_access) available?",
                        ['no', 'yes'],
                    ) == 'yes'
                    if cfg['finops_audit_logs_enabled']:
                        cfg['finops_audit_logs_project'] = safe_input("Audit-log sink project ID:")
                        cfg['finops_audit_logs_dataset'] = safe_input("Audit-log sink dataset:")
                        cfg['finops_audit_logs_table'] = safe_input(
                            "Audit-log table:", default="cloudaudit_googleapis_com_data_access"
                        )
                    self._print_finops_access_instructions()
            self.state.save_state()
        for key in self.FINOPS_KEYS:
            if key in cfg:
                data_config[key] = cfg[key]

    def _print_finops_access_instructions(self) -> None:
        cfg = self.state.config
        sa = self._finops_dbt_sa_email()
        project = cfg.get('finops_output_project') or cfg.get('secrets_bigquery_project_id') or cfg.get('gcp_project_id')
        click.echo("\n🔐 FinOps statistics run as: " + sa)
        click.echo("   Grant it access before the first run (the deployment does not change IAM):")
        click.echo(f"   • BigQuery Resource Viewer and BigQuery Data Editor on project {project} (metadata + output datasets)")
        datasets = []
        if cfg.get('finops_billing_export_enabled'):
            datasets.append((cfg['finops_billing_export_project'], cfg['finops_billing_export_dataset']))
        if cfg.get('finops_audit_logs_enabled'):
            datasets.append((cfg['finops_audit_logs_project'], cfg['finops_audit_logs_dataset']))
        for ds_project, ds in datasets:
            click.echo(f"   • BigQuery Data Viewer on dataset {ds_project}:{ds}, e.g.")
            click.echo(
                f"       bq add-iam-policy-binding --member=serviceAccount:{sa} "
                f"--role=roles/bigquery.dataViewer {ds_project}:{ds}"
            )
        click.echo("   The hourly job checks this access and reports what is missing on the /stats page.\n")

    def _prepare_data_service_parameters(self, service_file: str, service_config: dict, data_config: dict) -> dict:
        """Prepare parameters for a specific data service based on its configuration"""
        params = {
            'customer': self.state.config['customer'],
            'metadata_collector': self._get_metadata_collector(),
            'cluster_name': f"fast2dev-{self.state.config['customer']}-platform",
            'kube_config_path': self.state.kubeconfig_path,
            'dry_run': self.dry_run,
            'platform_environment': self.state.config.get('platform_environment'),
        }
        
        # Add project_id and region only for services that require them
        if 'project_id' in service_config.get('required_params', []):
            # ALWAYS explicitly pass project_id for GCP deployments to ensure services receive the value
            if self.state.config.get('cloud_provider') == 'gcp':
                if self.state.config.get('gcp_project_id'):
                    params['project_id'] = self.state.config['gcp_project_id']
                else:
                    params['project_id'] = f"fast2dev-{self.state.config['customer']}"
            else:
                # For other cloud providers, use the custom logic or None
                params['project_id'] = self.state.config.get('gcp_project_id') or f"fast2dev-{self.state.config['customer']}"
                
        if 'region' in service_config.get('required_params', []):
            if 'project_region' in self.state.config:
                params['region'] = self.state.config['project_region']
        
        # Add common parameters
        if 'domain_name' in service_config.get('required_params', []):
            params['domain_name'] = self.state.config['domain_name']
        
        if 'cloud_provider' in service_config.get('required_params', []):
            params['cloud_provider'] = self.state.config['cloud_provider']
        
        if 'namespace' in service_config:
            params['namespace'] = service_config['namespace']

        if service_file == "13.0_data_mcp_hub":
            for key in ('app_version', 'grafana_mcp_version', 'kubernetes_mcp_version', 'airbyte_mcp_version'):
                if service_config.get(key):
                    params[key] = service_config[key]

        if service_file == "12.0_control_plane":
            params['dwh_type'] = self.state.config.get('data_replication_destination_type') or 'bigquery'
            params['streaming_enabled'] = bool(self.state.config.get('streaming_enabled'))
            params['analysis_enabled'] = self._bi_enabled()
            params['dwh_database'] = self.state.config.get('secrets_motherduck_database') or '' if params['dwh_type'] == 'motherduck' else ''
            params['bq_region'] = self.state.config.get('secrets_bigquery_region') or self.state.config.get('project_region')
            params['finops'] = {key: data_config.get(key, self.state.config.get(key)) for key in self.FINOPS_KEYS}
            params['finops']['dbt_sa_email'] = self._finops_dbt_sa_email()
            params['data_orchestrator_repo_url'] = self.state.config.get('secrets_dag_repo_url')
            params['data_model_repo_url'] = self.state.config.get('secrets_data_repo_url')
            params['git_provider'] = self.state.config.get('secrets_git_provider')
            params['bq_project_id'] = self.state.config.get('secrets_bigquery_project_id')

        # Add chart versions - handle provider/system specific versions
        if service_file == "1.0_cicd_workload_runner":
            # Use git provider specific chart versions
            git_provider = data_config.get('git_provider', 'github')
            if 'providers' in service_config and git_provider in service_config['providers']:
                provider_config = service_config['providers'][git_provider]
                params['chart_version'] = provider_config.get('chart_version', service_config.get('chart_version', '0.80.1'))
            else:
                # Fallback to default version
                params['chart_version'] = service_config.get('chart_version', '0.80.1')
        elif service_file == "8.0_data_analysis":
            # Use BI system specific chart and app versions
            bi_system = data_config.get('bi_system', 'superset')
            if 'bi_systems' in service_config and bi_system in service_config['bi_systems']:
                bi_config = service_config['bi_systems'][bi_system]
                params['chart_version'] = bi_config.get('chart_version', service_config.get('chart_version', '0.15.0'))
                params['app_version'] = bi_config.get('app_version', service_config.get('app_version', '5.0.0'))
            else:
                # Fallback to default versions
                params['chart_version'] = service_config.get('chart_version', '0.15.0')
                params['app_version'] = service_config.get('app_version', '5.0.0')
        else:
            # Use default chart and app versions for other services
            if 'chart_version' in service_config:
                params['chart_version'] = service_config['chart_version']
            
            if 'app_version' in service_config:
                params['app_version'] = service_config['app_version']
        
        if 'alloy_chart_version' in service_config:
            params['alloy_chart_version'] = service_config['alloy_chart_version']

        # Add prerequest chart version for data governance
        if 'prerequest_chart_version' in service_config:
            params['prerequest_chart_version'] = service_config['prerequest_chart_version']
        
        # Add service-specific parameters
        if service_file == "1.0_cicd_workload_runner":
            params['git_provider'] = data_config.get('git_provider', 'github')
            params['git_runner_access_token'] = data_config.get('git_runner_access_token', '')
        
        if service_file == "4.0_data_replication":
            params['data_replication_default_destination_type'] = data_config.get('data_replication_default_destination_type', 'bigquery')
            params['oauth_chart_version'] = service_config.get('oauth2_proxy_chart_version', '10.7.4')

        if service_file == "4.5_data_streaming":
            params['oauth2_proxy_chart_version'] = service_config.get('oauth2_proxy_chart_version', '10.7.4')
            params['image_repository'] = service_config['image_repository']
            params['image_tag'] = service_config['image_tag']
            params['dwh_type'] = self.state.config.get('data_replication_destination_type') or 'bigquery'
            streaming_size = data_config.get('streaming_size') or self.state.config.get('streaming_size')
            params['size'] = self.STREAMING_SIZES[streaming_size] if streaming_size else None

        if service_file == "6.0_data_modeling":
            image_versions = service_config.get('image_versions', {})
            params['code_server_image'] = image_versions.get(
                'code_server_image',
                'docker.io/m7xlab/fast2dev-modeling-code-server:v4.150.0-1.2.0'
            )
            params['jupyterlab_image'] = image_versions.get(
                'jupyterlab_image',
                'docker.io/m7xlab/fast2dev-modeling-jupyterlab:v2026-11-16-1.1.0'
            )
            params['bi_system'] = data_config.get('bi_system') or self.state.config.get('data_bi_system', '')
            params['airflow_mcp_enabled'] = self.state.is_service_deployed("data_services", "5.0_data_orchestration")
            params['mcp_hub_enabled'] = True
            params['git_provider'] = self.state.config.get('secrets_git_provider', '')
            params['dwh_type'] = data_config.get('data_replication_default_destination_type') or self.state.config.get('secrets_data_warehouse_platform', '')
        
        if service_file == "8.0_data_analysis":
            params['bi_system'] = data_config.get('bi_system', 'superset')
            params['dwh_type'] = self.state.config.get('secrets_data_warehouse_platform', '')
        
        if service_file == "7.0_data_governance":
            params['opensearch_chart_version'] = service_config.get('opensearch_chart_version', '3.10.0')
            params['opensearch_app_version'] = service_config.get('opensearch_app_version', '3.10.0')
            params['vault_secrets'] = data_config.get('vault_secrets', '')
            params['data_replication_default_destination_type'] = data_config.get('data_replication_default_destination_type') or self.state.config.get('secrets_data_warehouse_platform', '')
            params['bi_system'] = data_config.get('bi_system') or self.state.config.get('data_bi_system', '')
            # Add prerequest chart version for data governance
            if 'prerequest_chart_version' in service_config:
                params['prerequest_chart_version'] = service_config['prerequest_chart_version']

        if service_file == "2.0_object_storage_operator":
            params['object_storage_class'] = data_config.get('object_storage_class', 'standard-xfs')

        # Add app_version for services that still use it (6.0_data_modeling now uses image_versions)
        if service_file in ("5.0_data_orchestration", "3.0_data_cicd_workflows"):
            if 'app_version' in service_config:
                params['app_version'] = service_config['app_version']
        if service_file in ("3.0_data_cicd_workflows", "13.0_data_mcp_hub"):
            params['bi_enabled'] = self._bi_enabled()
        
        # Remove skip_metadata from params as it's not a constructor parameter
        # It's handled by the metadata collector
        params.pop('skip_metadata', None)
        
        return params

    def _get_vault_token_from_k8s(self) -> str:
        """Get vault token from Kubernetes secret."""
        try:
            click.echo("🔍 Retrieving vault token from Kubernetes...")

            # Run kubectl command to get the vault token
            result = subprocess.run([
                "kubectl", "--kubeconfig", self.state.kubeconfig_path,
                "get", "secret", "vault-init", "-n", "vault",
                "-o", "jsonpath={.data.root-token}"
            ], capture_output=True, text=True, timeout=30)
            
            if result.returncode == 0 and result.stdout.strip():
                # Decode base64
                import base64
                vault_token = base64.b64decode(result.stdout.strip()).decode('utf-8')
                click.echo("✅ Vault token retrieved successfully from Kubernetes")
                return vault_token
            else:
                click.echo(f"❌ Failed to retrieve vault token: {result.stderr}")
                return ""
                
        except subprocess.TimeoutExpired:
            click.echo("❌ Timeout retrieving vault token")
            return ""
        except Exception as e:
            click.echo(f"❌ Error retrieving vault token: {str(e)}")
            return ""

    def _collect_vault_token(self) -> str:
        """Collect vault token from user or Kubernetes"""
        click.echo("\n🔐 Vault Token Configuration")
        click.echo("Data Governance requires a vault token for storing secrets.")
        
        choice = safe_select(
            "How would you like to provide the vault token?",
            [
                "Retrieve automatically from Kubernetes (recommended)",
                "Enter manually",
                "Skip for now (not recommended)"
            ]
        )
        
        if choice == "Retrieve automatically from Kubernetes (recommended)":
            vault_token = self._get_vault_token_from_k8s()
            if vault_token:
                return vault_token
            else:
                click.echo("⚠️ Automatic retrieval failed. Please enter manually.")
                return self._collect_vault_token_manual()
        elif choice == "Enter manually":
            return self._collect_vault_token_manual()
        else:
            click.echo("⚠️ Skipping vault token configuration. Data Governance may not work correctly.")
            return ""

    def _collect_vault_token_manual(self) -> str:
        """Collect vault token manually from user"""
        vault_token = safe_input(
            "Enter vault token (from vault-init secret in vault namespace):",
            validate=lambda text: len(text) > 0
        )
        return vault_token


# ---------------------------------------------------------------------------
# Shared wizard helpers (kept in main.py because they need click + safe_input
# from this module's namespace and are only used by the deployer).
# ---------------------------------------------------------------------------


import re as _re

_CIDR_RE = _re.compile(
    r"^("
    r"\d{1,3}(\.\d{1,3}){3}"      # dotted-quad IPv4
    r"|"
    r"[0-9a-fA-F:]+"                 # IPv6 (loose)
    r")"
    r"(/\d{1,3})?$"                 # optional /CIDR
)


def _is_valid_cidr(value: str) -> bool:
    """Return True if ``value`` looks like a usable IP or CIDR.

    Lenient on purpose: real CIDR validation (octet ranges, prefix
    bounds) is done at the Traefik/NetworkPolicy level; we only
    want to catch obvious garbage (empty, brackets, commas, etc.).
    """
    value = value.strip()
    if not value or " " in value or "," in value:
        return False
    if not _CIDR_RE.match(value):
        return False
    # Octet range check
    if "." in value:
        prefix = value.split("/")[0]
        for octet in prefix.split("."):
            try:
                if not 0 <= int(octet) <= 255:
                    return False
            except ValueError:
                return False
    return True


def _prompt_for_whitelisted_ips(*, simple_input: bool) -> list[str]:
    """Ask the user for the Traefik whitelisted IPs with a forgiving parser.

    The previous prompt was easy to mis-paste (the example string was
    in the prompt label and only commas worked as separators). This
    version:

    1. Accepts comma OR whitespace as a separator.
    2. Trims each entry.
    3. Validates each entry as a CIDR; warns on any bad entries and
       asks whether to keep or drop them.
    4. Shows the parsed result and asks for a [Y/n] confirm before
       saving. The user can say "no" and re-enter.

    Returns the final list (always non-empty — defaults to ``0.0.0.0/0``
    if the user refuses to provide anything).
    """
    import questionary as _q  # lazy; safe in TUI mode

    while True:
        click.echo(
            "\n🌐 Whitelisted IPs for Traefik (the LB will reject traffic from\n"
            "   any other source). Examples: 1.2.3.4/32, 192.168.0.0/16, 0.0.0.0/0 (any).\n"
            "   Separate with commas, spaces, or both. Leave empty to allow 0.0.0.0/0."
        )
        if simple_input:
            raw = safe_input(
                "Whitelisted IPs:",
                default="0.0.0.0/0",
            )
        else:
            raw = _q.text(
                "Whitelisted IPs:",
                default="0.0.0.0/0",
            ).ask() or ""

        # Split on comma or whitespace; trim; drop empties.
        parts = [p for p in _re.split(r"[\s,]+", raw.strip()) if p]

        if not parts:
            parts = ["0.0.0.0/0"]
            click.echo("ℹ️  No IPs given — defaulting to 0.0.0.0/0 (allow all).")

        # Validate.
        good = [p for p in parts if _is_valid_cidr(p)]
        bad = [p for p in parts if not _is_valid_cidr(p)]
        if bad:
            click.echo(f"⚠️  These don't look like valid CIDRs and will be dropped: {bad}")

        if not good:
            click.echo("❌  No valid CIDRs left. Please try again.")
            continue

        # Confirm.
        click.echo(f"  Whitelisted IPs to save: {good}")
        if simple_input:
            ok = click.confirm("Save this list?", default=True)
        else:
            ok = _q.confirm("Save this list?", default=True).ask()
        if ok:
            return good
        # else: loop and re-prompt


# Re-exported from cli.destroy — see there for the full implementation.
from cli.destroy import EnvironmentDestroyer, cleanup_local_environment  # noqa: E402,F401


def deploy_environment(config: str | None, interactive: bool | None, phase: int | None, simple_input: bool, state_file: str, show_config: bool, keycloak_help: bool, non_interactive: bool, destroy: bool, destroy_confirm: bool, cleanup: bool, logging_file: str | None = None, fix_kubeconfig: str | None = None, dry_run: bool = False, environment: str | None = None, upgrade: bool = False, only_services: str | None = None, destroy_all: bool = False, key_file: str | None = None, reset_services: bool = False, check_health: bool = False):
    """Deploy Fast2.Dev environment with configuration file or interactive setup."""
    set_upgrade(upgrade)
    set_only_services(only_services)

    # Handle fix-kubeconfig option (delegated to cli.fixers).
    if fix_kubeconfig:
        from cli.fixers import fix_kubeconfig as _fix_kubeconfig
        _fix_kubeconfig(fix_kubeconfig)
        return

    # Setup centralized logging (delegated to cli.logging).
    from cli.logging import setup_cli_logger
    cli_logger = setup_cli_logger(logging_file)

    # Helper function to log and echo
    def log_and_echo(message, level="info"):
        click.echo(message)
        if cli_logger:
            if level == "info":
                cli_logger.info(message)
            elif level == "error":
                cli_logger.error(message)
            elif level == "warning":
                cli_logger.warning(message)
            elif level == "debug":
                cli_logger.debug(message)
    
    if dry_run and (destroy or cleanup):
        click.echo("❌ --generate-only cannot be combined with --destroy or --cleanup")
        return
    if destroy_all and not destroy:
        click.echo("❌ --all is only valid together with --destroy (f2dev destroy --all)")
        raise SystemExit(RC_NEEDS_USER_INPUT)
    if non_interactive and not config:
        click.echo("❌ --non-interactive needs a configuration file: f2dev install --non-interactive --config <file>")
        raise SystemExit(RC_NEEDS_USER_INPUT)
    if state_file is None:
        state_file = GENERATE_ONLY_STATE_FILE if dry_run else DEPLOY_STATE_FILE

    with (generate_only_environment(echo=None) if dry_run else nullcontext()) as guard:
        state = None
        try:
            if dry_run:
                click.echo("\n" + "="*80)
                click.echo("[GENERATE-ONLY MODE]")
                click.echo("="*80)
                click.echo("The wizard runs as usual and every deployment and secret file is written,")
                click.echo("but nothing is deployed: no Terraform apply, no helm, kubectl or Vault calls,")
                click.echo("no git clone or push. All commands use a placeholder kubeconfig.")
                click.echo(f"Progress is kept in {state_file}; your deployment state is not touched.")
                click.echo("="*80 + "\n")

            # Initialize deployment state
            state = DeploymentState(path=state_file, record_progress=not dry_run)
            state.load_state(state_file)
        
            if check_health:
                from cli.destroy import EnvironmentDestroyer as _ED
                from cli.health_report import print_report
                kc = _ED(state_file)._ensure_kubeconfig()
                if not kc:
                    click.echo(f"❌ Kubeconfig not found ({state.kubeconfig_path})")
                    sys.exit(RC_DEPLOY_FAILED)
                sys.exit(0 if print_report(kc, _ED.CUSTOM_NAMESPACES, click.echo) else RC_DEPLOY_FAILED)

            if reset_services:
                if not state.infrastructure_deployed:
                    click.echo("❌ Phase 1 is not complete; nothing to reset.")
                    sys.exit(RC_DEPLOY_FAILED)
                if not destroy_confirm and not click.confirm(
                        "Remove every service from the cluster (phases 2-6) and deploy them again later?",
                        default=False):
                    click.echo("❌ Reset cancelled")
                    return
                if not EnvironmentDestroyer(state_file).reset_services():
                    sys.exit(RC_DEPLOY_FAILED)
                return

            # Handle destroy operation
            if destroy:
                # --destroy --all: rebuild local deployment state from the encrypted
                # deployment-files repository (phase 6) before tearing anything down.
                restored_plan = None
                # Phase 6 moves the rendered Terraform files into the deployment-files
                # repository, so a finalized environment cannot be destroyed from the local
                # copy alone. Restore it first, as --all does.
                if not destroy_all and needs_phase6_restore(state):
                    click.echo("ℹ️  Deployment files were moved to the deployment-files repository in phase 6; restoring them first.")
                    destroy_all = True
                if destroy_all:
                    # The config file is normally merged into state.config well after this
                    # point; load it now so the restore can read the finalization repo/token
                    # from --config even when the local state file never captured them.
                    if config:
                        try:
                            state.config.update(load_config_from_file(config))
                        except Exception:  # noqa: BLE001
                            pass
                    restored_plan = _restore_for_destroy(state_file, key_file, state.config, non_interactive)
                if not destroy_confirm:
                    click.echo("⚠️  WARNING: This will destroy the entire environment!")
                    click.echo("   This includes:")
                    click.echo("   - All Kubernetes resources (Helm charts, namespaces)")
                    click.echo("   - Cloud infrastructure (GCP/AWS/Azure resources)")
                    click.echo("   - All data and configurations")
                    click.echo("")
                    confirm = click.confirm("Are you sure you want to proceed with destruction?", default=False)
                    if not confirm:
                        click.echo("❌ Destruction cancelled")
                        return
            
                click.echo("🗑️  Starting environment destruction...")
                destroy_manager = EnvironmentDestroyer(state_file)
                destroy_manager.destroy_environment()
                if destroy_all and restored_plan is not None:
                    _cleanup_after_destroy_all(restored_plan)
                return
        
            # Handle cleanup operation
            if cleanup:
                click.echo("🧹 Starting cleanup of local temporary deployment files...")
                try:
                    cleanup_local_environment()
                    click.echo("✅ Cleanup completed successfully!")
                    return
                except Exception as e:
                    click.echo(f"❌ Cleanup failed: {str(e)}")
                    return
        
            # Determine if we should run in non-interactive mode
            run_non_interactive = non_interactive or (config and not interactive)
        
            # Handle show-config option
            if show_config:
                if not state.config:
                    click.echo("❌ No deployment configuration found. Please run a deployment first.")
                    return
            
                deployment = DeploymentManager(state, logger=cli_logger, dry_run=dry_run, use_simple_input=simple_input)
                deployment.show_configuration_summary()
                return
        
            # Handle keycloak-help option
            if keycloak_help:
                if not state.config:
                    click.echo("❌ No deployment configuration found. Please run a deployment first.")
                    return
            
                deployment = DeploymentManager(state, logger=cli_logger, dry_run=dry_run, use_simple_input=simple_input)
                deployment._show_keycloak_setup_help()
                return
        
            # Load configuration from file if provided
            if config:
                click.echo(f"\n📂 Loading configuration from {config}")
                if not Path(config).exists():
                    click.echo(f"❌ Configuration file not found: {config}")
                    return
            
                # Load configuration and update state
                config_data = load_config_from_file(config)
                state.config.update(config_data)
                state.save_state(state_file)
                click.echo("✅ Configuration loaded successfully")

            if environment:
                state.config['platform_environment'] = environment
                state.save_state(state_file)

            # In non-interactive mode, skip all user prompts
            if run_non_interactive:
                if not state.config:
                    click.echo("❌ No configuration found. Please provide a configuration file.")
                    return
            
                click.echo("\n🤖 Running in non-interactive mode...")

                if not state.config.get('platform_environment'):
                    state.config['platform_environment'] = resolve_environment(None, state.config.get('cloud_provider'))
                    state.save_state(state_file)
                    click.echo(f"ℹ️  No environment configured, using '{state.config['platform_environment']}' (set basic.environment or --environment to change)")
            
                # Check if we should skip confirmations
                skip_confirmations = state.config.get('skip_confirmations', False)
                if skip_confirmations:
                    click.echo("⚠️  Skipping confirmations as configured")
                else:
                    click.echo("ℹ️  Confirmations will be shown for critical steps (e.g., Keycloak configuration)")
            
                # Create deployment manager
                deployment = DeploymentManager(state, config_file=config, non_interactive=True, logger=cli_logger, dry_run=dry_run, use_simple_input=simple_input)
            
                # Determine which phases to run
                phases_to_run = state.config.get('phases_to_run', 'all')
                if phases_to_run == 'all':
                    phases_to_run = list(range(1, 7))
                elif isinstance(phases_to_run, str):
                    phases_to_run = [int(p.strip()) for p in phases_to_run.split(',')]
            
                # Run phases
                for phase_num in phases_to_run:
                    if not deployment.run_phase(phase_num):
                        click.echo(f"❌ Phase {phase_num} failed")
                        raise SystemExit(RC_DEPLOY_FAILED)
            
                state.save_state(state_file)
                if dry_run:
                    _print_generate_only_summary(state, state_file, guard)
                else:
                    click.echo("\n✅ Non-interactive deployment completed successfully!")
                return
        
            # Interactive mode
            click.echo("\n🚀 Fast2.Dev Platform Deployment CLI")
        
            # Check if there's an existing deployment state to show
            if state.config and any([state.infrastructure_deployed, state.secrets_generated, state.repositories_configured, 
                                    state.infra_services_deployed, state.data_services_deployed, state.deployment_finalized]):
                click.echo("\n📋 Existing Deployment Found:")
                click.echo(f"  Customer: {state.config.get('customer', 'Not set')}")
                click.echo(f"  Email: {state.config.get('user_email', 'Not set')}")
                click.echo(f"  Cloud Provider: {state.config.get('cloud_provider', 'Not set')}")
                click.echo(f"  Environment: {state.config.get('platform_environment', 'Not set')}")
                click.echo(f"  Domain: {state.config.get('domain_name', 'Not set')}")
                click.echo(f"  Terraform State: {state.config.get('gcp_terraform_state', 'Not set')}")
                click.echo(f"  Infrastructure Deployed: {'✅' if state.infrastructure_deployed else '❌'}")
                click.echo(f"  Secrets Generated: {'✅' if state.secrets_generated else '❌'}")
                click.echo(f"  Repositories Configured: {'✅' if state.repositories_configured else '❌'}")
                click.echo(f"  Infra Services Deployed: {'✅' if state.infra_services_deployed else '❌'}")
                click.echo(f"  Data Services Deployed: {'✅' if state.data_services_deployed else '❌'}")
                click.echo(f"  Deployment Finalized: {'✅' if state.deployment_finalized else '❌'}")
            else:
                click.echo("\n📋 No existing deployment found")
        
            # Ask user what they want to do; resuming is the default when a deployment exists
            has_deployment = bool(state.config) and any([
                state.infrastructure_deployed, state.secrets_generated, state.repositories_configured,
                state.infra_services_deployed, state.data_services_deployed, state.deployment_finalized])
            options = ["Start new deployment", "Continue existing deployment", "Exit"]
            if has_deployment:
                options = ["Continue existing deployment", "Start new deployment", "Exit"]
            choice = safe_select("What would you like to do?", options)
        
            if choice == "Exit":
                click.echo("👋 Goodbye!")
                return
            elif choice == "Start new deployment":
                # Fresh start = FULLY clean state. The wizard re-runs and
                # re-prompts for everything (customer, cloud, creds, IPs,
                # DNS provider, cert provider, etc.). No stale data in
                # the state file. If the user wants a "switch customer"
                # or a clean retry, they pick this. Secrets are NOT
                # preserved.
                click.echo("🗑️ Starting fresh deployment (state cleaned)")
                if state.config.get("customer"):
                    for p in cleanup_customer_secrets(state.config["customer"], everything=True):
                        click.echo(f"🧹 cleaned secrets file: {p}")
                # Reset every field. The wizard will re-populate them as
                # the run proceeds (customer, cloud, DNS, cert, IPs,
                # deployment_mode, kubeconfig_path, etc.). No stale data.
                state.config = {}
                state.kubeconfig_path = None
                for k in ("infrastructure_deployed", "secrets_generated",
                          "repositories_configured", "infra_services_deployed",
                          "data_services_deployed", "deployment_finalized"):
                    if hasattr(state, k):
                        setattr(state, k, False)
                state.deployed_services = {
                    "infrastructure_services": {},
                    "data_services": {},
                }
                state.save_state(state_file)
            elif choice == "Continue existing deployment":
                if not state.config:
                    click.echo("❌ No existing deployment to continue. Starting fresh.")
                    state = DeploymentState(path=state_file, record_progress=not dry_run)
                else:
                    click.echo("✅ Continuing existing deployment")
        
            # Load or collect configuration
            if not state.config:
                state.config = collect_basic_config(use_simple_input=simple_input)
                state.save_state(state_file)
            else:
                click.echo("✅ Using existing configuration from state file")
                if not state.config.get('platform_environment'):
                    click.echo("\nℹ️  This deployment has no environment set yet.")
                    state.config['platform_environment'] = collect_platform_environment(use_simple_input=simple_input)
                    state.save_state(state_file)

            # Show deployment configuration summary
            if state.config:
                # Only show configuration if the new parameters are actually set
                terraform_state = state.config.get('gcp_terraform_state')
                gke_deployment_type = state.config.get('gcp_gke_deployment_type')
            
                if terraform_state and gke_deployment_type:
                    click.echo("🎯 Deployment Configuration:")
                    click.echo(f"   • State Backend: {terraform_state.upper()}")
                    click.echo(f"   • GKE Type: {gke_deployment_type.upper()}")
                
                    if terraform_state == 'local':
                        click.echo("   • Note: Infrastructure files will be saved locally")
                    if gke_deployment_type == 'zonal':
                        click.echo("   • Note: Single zone deployment (cheaper/faster)")
                    elif gke_deployment_type == 'multizone':
                        click.echo("   • Note: Multi-zone deployment (production-ready)")
                else:
                    click.echo("🎯 Deployment Configuration: Basic configuration loaded")
                    click.echo("   • State Backend: Will be configured during deployment")
                    click.echo("   • GKE Type: Will be configured during deployment")

            # Show current state (only if we have config and not in initial choice)
            if state.config:
                deployment = DeploymentManager(state, logger=cli_logger, dry_run=dry_run, use_simple_input=simple_input)
                deployment.show_deployment_status()

            # Create deployment manager
            deployment = DeploymentManager(state, logger=cli_logger, dry_run=dry_run, use_simple_input=simple_input)
        
            # Run specific phase or all phases
            if phase:
                success = deployment.run_phase(phase)
            else:
                if safe_select("Run all phases or specific phase?", ['All phases', 'Specific phase']) == 'All phases':
                    success = deployment.run_all_phases()
                else:
                    # Show phase descriptions
                    click.echo("\n📋 Available Phases:")
                    click.echo("  1. Infrastructure Deployment - Deploy cloud infrastructure")
                    click.echo("  2. Generate Platform Secrets - Create platform secrets and SSH keys")
                    click.echo("  3. Configure Repositories - Set up data platform repositories")
                    click.echo("  4. Deploy Infrastructure Services - Deploy Kubernetes infrastructure services")
                    click.echo("  5. Deploy Data Services - Deploy data platform services")
                    click.echo("  6. Finalize Deployment - Save deployment files to repository")
                    click.echo("")
                    phase_num = int(safe_input("Enter phase number (1-6)", validate=lambda x: x.isdigit() and 1 <= int(x) <= 6))
                    success = deployment.run_phase(phase_num)
        
            if success:
                state.save_state(state_file)
                if dry_run:
                    _print_generate_only_summary(state, state_file, guard)
                else:
                    click.echo(f"\n✅ Deployment completed successfully! State saved to {state_file}")
            else:
                if dry_run:
                    click.echo(f"\n❌ Generate-only run failed! Progress saved to {state_file}")
                else:
                    click.echo(f"\n❌ Deployment failed! State saved to {state_file}")

        except KeyboardInterrupt:
            saved = False
            try:
                if state is not None:
                    state.save_state(state_file)
                    saved = True
            except Exception:
                pass
            if saved:
                click.echo(f"\n⚠️  Interrupted. State saved to {state_file}.")
            else:
                click.echo("\n⚠️  Interrupted.")
            click.echo("   Run f2dev install to continue.")
            return
        except Exception as e:
            click.echo(f"\n❌ Error: {str(e)}", err=True)
            raise click.Abort()

def _print_generate_only_summary(state, state_file: str, guard) -> None:
    """List what a generate-only run wrote and what it skipped; never prints values."""
    from collections import Counter

    click.echo("\n" + "="*80)
    click.echo("[GENERATE-ONLY COMPLETE]")
    click.echo("="*80)
    written = files_written_since(guard.started)
    for title, paths in group_files(written).items():
        click.echo(f"\n{title} ({len(paths)}):")
        for path in paths:
            click.echo(f"  - {path}")
    repositories = generated_repositories()
    if repositories:
        click.echo(f"\nRepositories, initial content for your DAG and dbt repos ({len(repositories)}):")
        for path, count in repositories.items():
            click.echo(f"  - {path}/ ({count} files)")
    if guard.skipped:
        counts = Counter(guard.skipped)
        click.echo(f"\nSkipped {len(guard.skipped)} remote calls: " + ", ".join(f"{name} x{n}" for name, n in counts.most_common()))
    customer = state.config.get('customer', 'unknown')
    click.echo("")
    click.echo(f"⚠️  {vault_structure_path(customer)} holds every platform password in plain text,")
    click.echo("   and the rendered values and realm files contain some of them too.")
    click.echo("   Keep them private, and delete the secrets file once the platform is deployed.")
    click.echo("   Values that come from Terraform (cluster, external IP, service account keys)")
    click.echo("   are placeholders until the infrastructure exists.")
    click.echo("")
    click.echo("To deploy, run the installer without --generate-only. It starts from phase 1;")
    click.echo(f"reuse the answers with: f2dev install --state-file {state_file}")
    click.echo("="*80)


def _restore_from_repo(repo_url: str, key_file: str | None, state_file: str) -> None:
    """--from-repo: decrypt the deployment-files repository back into this installer."""
    from cli.restore import RestoreError, resolve_key, restore_from_repo

    click.echo(f"\n📥 Restoring deployment files from {repo_url}")
    key = resolve_key(key_file, os.environ.get("KUBECONFIG"))
    if not key:
        key = click.prompt("Deployment-files encryption key", hide_input=True).strip()
    token = os.environ.get("FAST2DEV_GIT_TOKEN") or click.prompt(
        "Git access token for the repository (empty for SSH or a public repository)",
        default="", hide_input=True, show_default=False).strip() or None

    def confirm(existing):
        click.echo(f"⚠️  {len(existing)} of these files already exist here and will be overwritten, for example:")
        for path in existing[:5]:
            click.echo(f"  - {path}")
        return click.confirm("Overwrite them?", default=False)

    try:
        plan = restore_from_repo(repo_url, key, state_file, access_token=token, confirm=confirm, echo=click.echo)
    except RestoreError as exc:
        click.echo(f"❌ {exc}")
        raise SystemExit(RC_DEPLOY_FAILED)
    click.echo(f"✅ Restored. Continue with: f2dev install --state-file {state_file}")
    click.echo(f"   The secrets file for '{plan.customer}' holds every platform password in plain text; keep it private.")


def _restore_for_destroy(state_file: str, key_file: str | None,
                         config: dict | None = None, non_interactive: bool = False) -> None:
    """--destroy --all: pull the environment back from its encrypted deployment-files
    repository before tearing it down. Interactively this prompts for the repository, a git
    token and the encryption key. Non-interactively every value comes from the deployment
    state/config (finalization repo + token) and from the on-disk encryption key, so the
    restore never blocks on a prompt. Used on a fresh machine where no local deployment
    state exists."""
    from cli.restore import RestoreError, resolve_key, restore_from_repo

    config = config or {}
    click.echo("\n📥 --destroy --all: restoring the environment from its deployment-files repository first")
    repo_url = (config.get("finalization_git_repo_url") or "").strip()
    if not repo_url and not non_interactive:
        repo_url = click.prompt("Deployment-files repository URL (configured in phase 6)").strip()
    if not repo_url:
        click.echo("❌ No deployment-files repository URL found in config (finalization.git_repo_url).")
        raise SystemExit(RC_DEPLOY_FAILED)

    token = (os.environ.get("FAST2DEV_GIT_TOKEN")
             or (config.get("finalization_git_access_token") or "").strip() or None)
    if not token and not non_interactive:
        token = click.prompt(
            "Git access token to clone the repository (empty for SSH or a public repository)",
            default="", hide_input=True, show_default=False).strip() or None

    key = resolve_key(key_file, os.environ.get("KUBECONFIG"))
    if not key:
        # Fall back to the key phase 6 wrote next to the local state before prompting.
        customer = (config.get("customer") or "").strip()
        if customer:
            default_key = Path(__file__).resolve().parent / "state" / "secrets" / f"{customer}_deployment_files.key"
            if default_key.is_file():
                key = default_key.read_text().strip()
    if not key and not non_interactive:
        key = click.prompt("Deployment-files encryption key", hide_input=True).strip()
    if not key:
        click.echo("❌ No deployment-files encryption key found (pass --key-file, set "
                   "FAST2DEV_DEPLOYMENT_KEY, or keep state/secrets/<customer>_deployment_files.key).")
        raise SystemExit(RC_DEPLOY_FAILED)

    def confirm(existing):
        click.echo(f"⚠️  {len(existing)} local files will be overwritten with the repository copy before destroy.")
        return True

    try:
        plan = restore_from_repo(repo_url, key, state_file, access_token=token, confirm=confirm, echo=click.echo)
    except RestoreError as exc:
        click.echo(f"❌ {exc}")
        raise SystemExit(RC_DEPLOY_FAILED)
    click.echo(f"✅ Restored '{plan.customer}' ({plan.cloud_provider}); proceeding to destroy.\n")
    return plan


def _cleanup_after_destroy_all(plan) -> None:
    """Remove everything --destroy --all restored, plus the sensitive local artifacts and
    local state/logs, leaving the platform folder ready for a fresh environment.

    Safe to run even if the destroy did not fully succeed: the deployment-files repository
    and its remote Terraform state are untouched, so --destroy --all can simply be run again."""
    from pathlib import Path as _Path

    from cli.state import secrets_dir, vault_structure_path

    click.echo("\n🧹 Cleaning local deployment files (making the folder ready for a new environment)...")
    targets = [_Path(p) for p in plan.files]
    targets.append(_Path(vault_structure_path(plan.customer)))
    targets.append(secrets_dir() / f"{plan.customer}_deployment_files.key")

    removed = 0
    emptied_parents = set()
    for path in targets:
        try:
            if path.is_file():
                path.unlink()
                removed += 1
                emptied_parents.add(path.parent)
        except OSError:
            pass

    # Remove the caches, lock files and logs that terraform/terragrunt init recreates
    # during the destroy, under every terragrunt tree, so nothing stale is left behind.
    import shutil as _shutil

    for tg_root in _Path("terraform").glob("*/terragrunt"):
        for cache in list(tg_root.rglob(".terragrunt-cache")) + list(tg_root.rglob(".terraform")):
            if cache.is_dir():
                _shutil.rmtree(cache, ignore_errors=True)
                removed += 1
        for junk in (list(tg_root.rglob(".terraform.lock.hcl"))
                     + list(tg_root.rglob("gke_gcloud_auth_plugin_cache"))
                     + list(tg_root.rglob("*_deployment.log"))):
            try:
                junk.unlink()
                removed += 1
                emptied_parents.add(junk.parent)
            except OSError:
                pass

    # Terragrunt downloads modules and records backend metadata under TG_DOWNLOAD_DIR
    # (a short path outside the repo, e.g. /tmp/terragrunt-cache). It is keyed by module
    # source, so a later deployment with a different customer reuses the same cache dir and
    # its stale backend metadata, breaking init with "Backend configuration changed". The
    # destroy has already torn down the state these dirs held, so remove them too.
    tg_download_dir = os.environ.get("TG_DOWNLOAD_DIR")
    if tg_download_dir:
        tg_cache = _Path(tg_download_dir)
        if tg_cache.is_dir():
            _shutil.rmtree(tg_cache, ignore_errors=True)
            removed += 1

    # Prune directories left empty, bounded to the generated trees so source dirs survive.
    bases = ("terraform", "charts")
    for parent in sorted(emptied_parents, key=lambda p: len(p.parts), reverse=True):
        cur = parent
        while cur != cur.parent and cur.parts and cur.parts[0] in bases:
            try:
                cur.rmdir()  # only succeeds while empty
            except OSError:
                break
            cur = cur.parent

    try:
        cleanup_local_environment()
    except Exception:  # noqa: BLE001
        pass

    click.echo(f"  ✅ Removed {removed} restored and sensitive files; local state and logs cleared")
    click.echo("  💡 The folder is ready for a fresh deployment: f2dev install")


@click.command()
@click.option('--config', '-c', type=str, help='Path to configuration file (YAML)')
@click.option('--interactive/--no-interactive', default=None, help='Run in interactive mode')
@click.option('--phase', type=int, help='Execute specific phase only (1-6): 1=Infrastructure, 2=Secrets, 3=Repositories, 4=Infra Services, 5=Data Services, 6=Finalize')
@click.option('--simple-input', is_flag=True, help='Use simple input method (better for pasting)')
@click.option('--state-file', type=str, default=None, help='Path to state file (default cli/state/deployment_state.json, or cli/state/generated_state.json with --generate-only)')
@click.option('--show-config', is_flag=True, help='Show configuration summary and exit')
@click.option('--keycloak-help', is_flag=True, help='Show Keycloak setup help and exit')
@click.option('--non-interactive', is_flag=True, help='Run without questions; every answer comes from --config <file> (required), missing optional answers take their defaults')
@click.option('--destroy', is_flag=True, help='Destroy entire environment (infrastructure + Kubernetes resources)')
@click.option('--all', 'destroy_all', is_flag=True, help='With --destroy: first restore the environment from its encrypted deployment-files repository (prompts repository URL, git token and encryption key), then destroy everything. Use on a fresh machine with no local deployment state.')
@click.option('--destroy-confirm', is_flag=True, help='Skip confirmation for destroy operation')
@click.option('--cleanup', is_flag=True, help='Clean up local temporary deployment files (state files, logs, etc.)')
@click.option('--logging-file', type=str, help='Path to log file for deployment output (captures all CLI and deployment logs)')
@click.option('--fix-kubeconfig', type=str, help='Fix kubeconfig file with correct gke-gcloud-auth-plugin path')
@click.option('--generate-only', '--dry-run', 'dry_run', is_flag=True, help='Run the wizard and write every deployment and secret file without deploying: no Terraform apply, no helm/kubectl/Vault calls, no git push. --dry-run is an alias.')
@click.option('--environment', type=click.Choice(['production', 'development']), default=None, help='Platform environment: production (high availability, full resources) or development (single instances, reduced resources)')
@click.option('--from-repo', 'from_repo', type=str, default=None, help='Restore every deployment file, the secrets file and the installer state from an encrypted deployment-files repository (written by phase 6), then exit. Git token: FAST2DEV_GIT_TOKEN or prompt.')
@click.option('--services', 'only_services', type=str, default=None, help='Comma-separated services for phases 4 and 5, e.g. data_orchestration,control_plane; others are left untouched (use with --upgrade to redeploy only these)')
@click.option('--upgrade', is_flag=True, help='Phases 4 and 5 deploy every service again, including services already on the cluster (upgrade an existing install to this version)')
@click.option('--check', 'check_health', is_flag=True, help='Show the platform health report (services, certificates, HTTPS endpoints) and exit; changes nothing')
@click.option('--reset-services', 'reset_services', is_flag=True, help='Remove everything phases 2-6 installed on the cluster (Helm releases, namespaces, CRDs) and reset their state; Phase 1 infrastructure and your answers are kept. Then run the wizard again.')
@click.option('--key-file', 'key_file', type=str, default=None, help='File with the deployment-files encryption key (for --from-repo). Default: FAST2DEV_DEPLOYMENT_KEY, then the key in Vault via KUBECONFIG, then a prompt.')
def cli(config: str | None, interactive: bool | None, phase: int | None, simple_input: bool, state_file: str, show_config: bool, keycloak_help: bool, non_interactive: bool, destroy: bool, destroy_all: bool, destroy_confirm: bool, cleanup: bool, logging_file: str | None, fix_kubeconfig: str | None, dry_run: bool, environment: str | None, from_repo: str | None = None, key_file: str | None = None, upgrade: bool = False, only_services: str | None = None, reset_services: bool = False, check_health: bool = False):
    """Fast2.Dev Platform Deployment CLI"""
    try:
        if from_repo:
            _restore_from_repo(from_repo, key_file, state_file or DEPLOY_STATE_FILE)
            return
        deploy_environment(config, interactive, phase, simple_input, state_file, show_config, keycloak_help, non_interactive, destroy, destroy_confirm, cleanup, logging_file, fix_kubeconfig, dry_run, environment, upgrade, only_services, destroy_all, key_file, reset_services, check_health)
    except KeyboardInterrupt:
        click.echo("\n⚠️  Interrupted. Run f2dev install to continue.")
        return


if __name__ == '__main__':
    cli()
import logging
import subprocess
import os
import base64
from datetime import datetime
import json
from jinja2 import Environment, FileSystemLoader, select_autoescape
import argparse
import sys
from cli.state import vault_structure_path
from utils.helm_utils import add_or_keep_helm_repo

logger = logging.getLogger(__name__)
from utils.environment_profiles import ENVIRONMENTS, resolve_environment, service_size

class SecretManager:
    def __init__(self, chart_version, customer, metadata_collector, cluster_name=None, kube_config_path=None, hc_vault_chart_version=None,  namespace="vault", dry_run=False, platform_environment=None, domain_name="fast2.dev"):
        self.deployment_environment = "infrastructure-services"
        self.namespace = namespace
        self.customer = customer
        self.domain_name = domain_name or "fast2.dev"
        self.customer_root_domain = f"{self.customer}.{self.domain_name}"
        self.metadata_collector = metadata_collector
        self.dry_run = dry_run
        self.platform_environment = resolve_environment(platform_environment, None)
        self.size = service_size("secret_operator", self.platform_environment)
        self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
        self.kube_config = kube_config_path if kube_config_path else f'/tmp/{self.cluster_name}-kubeconfig.yaml'
        #Service specific 
        self.chart_version_hc_vault = hc_vault_chart_version
        self.deployment_name_vault = "vault"
        self.chart_repo_name_hc_vault = "hashicorp"
        self.chart_repo_hc_vault = "https://helm.releases.hashicorp.com"
        self.chart_name_hc_vault = "hashicorp/vault"
        self.values_path_hc_vault = "charts/infra_services_charts/secret_manager/values.yaml"
        self.render_template_values_path_hc_vault = "charts/infra_services_charts/secret_manager/template_values.yaml"
        self.values_path_extra_hc_vault = "charts/infra_services_charts/secret_manager/values_extra.yaml"
        self.render_template_values_extra_path_hc_vault = "charts/infra_services_charts/secret_manager/template_values_extra.yaml"
        self.secret_file = str(vault_structure_path(customer))
        self.chart_version = chart_version
        self.deployment_name = "secret-operator"
        self.chart_repo_name = "external-secrets"
        self.chart_repo = "https://charts.external-secrets.io"
        self.chart_name = "external-secrets/external-secrets"
        self.values_path = "charts/infra_services_charts/secret_manager_operator/values.yaml"
        self.values_extra_path = "charts/infra_services_charts/secret_manager_operator/values_extra.yaml"
        self.render_template_values_path = "charts/infra_services_charts/secret_manager_operator/template_values.yaml"
        self.render_template_values_extra_path = "charts/infra_services_charts/secret_manager_operator/template_values_extra.yaml"
        #MetadataCollection
        self.app_name = self.chart_name.split('/')[1]

    def deploy_service(self, chart_repo_name, chart_repo, deployment_name, chart_name, chart_version, namespace, values_path ):
        # Properly add and update the Helm repo
        add_or_keep_helm_repo(chart_repo_name, chart_repo)
        self.execute_command(["helm", "repo", "update", chart_repo_name])
        # Formulate the Helm upgrade command properly as a list
        helm_command = [
            "helm", "upgrade", "-i", deployment_name, chart_name,
            "--version", chart_version,
            "--namespace", namespace,
            "--create-namespace",
            "--wait",
            "--values", values_path,
            "--kubeconfig", self.kube_config
        ]
        self.execute_command(helm_command)

    def get_deployed_app_version(self, deployment_name, namespace ):
        command = ["helm", "ls", "--deployed", "-f", deployment_name, "-n", namespace, "--kubeconfig", self.kube_config, "--output", "json"]
        result = self.execute_command(command)
        if result:
            # Parse JSON output
            deployments = json.loads(result)
            if deployments and isinstance(deployments, list):
                # Assuming there's only one matching deployment
                return deployments[0]['app_version']
        return "No deployed version found"

    def deploy_extra_service(self, extra_value_path, namespace):
        kubectl_command = [
            "kubectl", "apply", "-f", extra_value_path, "--namespace", namespace, "--kubeconfig", self.kube_config
        ]
        self.execute_command(kubectl_command)

    def deploy_extra_secrets(self, secret_value_path, namespace):
        """Deploy secrets using kubectl apply, which is idempotent and can be run multiple times"""
        # First, create a temporary file with the secret manifest
        secret_manifest = f"""
apiVersion: v1
kind: Secret
metadata:
  name: vault-secrets
  namespace: {namespace}
type: Opaque
data:
  vault-secrets.json: {self._get_base64_encoded_file_content(secret_value_path)}
"""
        # Write the manifest to a temporary file
        temp_manifest_path = f"/tmp/vault-secrets-{namespace}.yaml"
        with open(temp_manifest_path, 'w') as f:
            f.write(secret_manifest)
        
        # Apply the secret manifest
        kubectl_apply_command = [
            "kubectl", "apply", "-f", temp_manifest_path, "--kubeconfig", self.kube_config
        ]
        self.execute_command(kubectl_apply_command)
        
        # Clean up the temporary file
        if os.path.exists(temp_manifest_path):
            os.remove(temp_manifest_path)
    
    def _get_base64_encoded_file_content(self, file_path):
        """Get base64 encoded content of a file"""
        with open(file_path, 'rb') as f:
            return base64.b64encode(f.read()).decode('utf-8')

    def execute_command(self, command):
        cmd_str = ' '.join(command)
        
        # Dry-run mode: show command without executing
        if self.dry_run:
            print(f"[DRY-RUN] Would execute: {cmd_str}")
            return ""  # Return mock success
        
        try:
            print("Executing command:", cmd_str)
            result = subprocess.run(command, check=True, capture_output=True, text=True)
            print("Command output:", result.stdout)
            return result.stdout
        except subprocess.CalledProcessError as e:
            print(f"Command failed: {e.cmd}")
            print(f"Status code: {e.returncode}")
            print(f"Output: {e.stdout}")
            print(f"Error: {e.stderr}")
            raise Exception(f"Execution failed for command {cmd_str}: {e.stderr}")

    def render_template(self, template_path, output_path, context):
        env = Environment(autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False), loader=FileSystemLoader(os.path.dirname(template_path)))
        template = env.get_template(os.path.basename(template_path))
        output = template.render({**context, 'size': self.size, 'platform_environment': self.platform_environment})
        with open(output_path, 'w') as f:
            f.write(output)


    def _get_vault_oidc_client(self):
        """Load Vault OIDC client id/secret from the customer vault structure.

        Expected path (same layout as IDP SSO clients):
          /idp-sso/sso-clients-secrets/secret-manager/{ClientID,ClientSecret}
        """
        with open(self.secret_file, "r") as f:
            vault_data = json.load(f)
        try:
            node = vault_data["idp-sso"]["sso-clients-secrets"]["secret-manager"]
        except KeyError as e:
            raise KeyError(
                "Missing idp-sso/sso-clients-secrets/secret-manager in "
                f"{self.secret_file}. Add ClientID/ClientSecret for the Vault "
                "OIDC client (control-plane proxy)."
            ) from e
        client_id = node.get("ClientID") or node.get("client_id")
        client_secret = node.get("ClientSecret") or node.get("client_secret")
        if not client_id or not client_secret or client_secret == "random":
            raise ValueError(
                "Vault OIDC ClientID/ClientSecret must be set "
                "(not placeholder 'random') under "
                "idp-sso/sso-clients-secrets/secret-manager/"
            )
        return client_id, client_secret

    def _deploy_vault_oidc_secret(self, client_id, client_secret):
        """Create/update the K8s Secret consumed by Job vault-oidc-config."""
        keycloak_url = f"https://login.{self.customer_root_domain}"
        public_base = f"https://{self.customer_root_domain}"
        # stringData so kubectl apply is readable; cluster stores base64.
        secret_manifest = f"""apiVersion: v1
kind: Secret
metadata:
  name: vault-oidc-config
  namespace: {self.namespace}
  labels:
    app.kubernetes.io/name: vault-oidc-config
    app.kubernetes.io/component: oidc
type: Opaque
stringData:
  keycloak-url: "{keycloak_url}"
  keycloak-realm: "{self.customer}"
  client-id: "{client_id}"
  client-secret: "{client_secret}"
  public-base-url: "{public_base}"
  group-vault: "/Data Platform Services/Vault"
  group-admins: "/Access Management/Administrators"
"""
        temp_path = f"/tmp/vault-oidc-config-{self.namespace}.yaml"
        with open(temp_path, "w") as f:
            f.write(secret_manifest)
        self.execute_command([
            "kubectl", "apply", "-f", temp_path, "--kubeconfig", self.kube_config
        ])
        if os.path.exists(temp_path):
            os.remove(temp_path)

    def _refresh_secret_file_from_vault(self):
        """Take current values from a running Vault before the populator writes the file back.

        Jobs and operators rotate values in Vault (DataHub tokens, rotated keys). Without this, a later
        phase 4 run would overwrite them with the older values of the local file. A new Vault has none
        of the paths and leaves the file as it is.
        """
        if self.dry_run:
            return
        if not self._vault_initialized():
            logger.info("Vault not initialized yet (fresh deploy); keeping the local secrets file")
            return
        try:
            from utils.vault_structure_sync import refresh_from_vault
            stats = refresh_from_vault(self.secret_file, self.kube_config, self.namespace)
            logger.info(f"Secrets file refreshed from Vault: {stats}")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"⚠️ Vault is initialized but its current values could not be read ({e}); "
                           "the local secrets file is used and may overwrite values rotated in Vault")

    def _vault_initialized(self) -> bool:
        """The vault-init secret exists once Vault was initialized (holds the root token)."""
        res = subprocess.run(["kubectl", "get", "secret", "vault-init", "-n", self.namespace,
                              "--kubeconfig", self.kube_config, "--ignore-not-found", "-o", "name"],
                             capture_output=True, text=True)
        return bool(res.stdout.strip())

    def _wait_for_vault_config_jobs(self, timeout_seconds: int = 600):
        """Block until Vault auth + policies + paths exist.

        The next services (cert-manager first) write to Vault right away. Without this wait they
        run while vault-populator is still creating the policies and get 403 on their paths.
        vault-oidc-config is not awaited: it waits for Keycloak, which deploys later in phase 4.
        """
        if self.dry_run:
            return
        for job in ("vault-auth-config", "vault-populator"):
            logger.info(f"Waiting for Job {job} to complete (up to {timeout_seconds}s)")
            self.execute_command([
                "kubectl", "wait", "--for=condition=complete", f"job/{job}",
                "--namespace", self.namespace,
                f"--timeout={timeout_seconds}s",
                "--kubeconfig", self.kube_config,
            ])

    def _reset_vault_config_jobs(self):
        """Delete completed config Jobs so kubectl apply can recreate them."""
        for job in ("vault-auth-config", "vault-populator", "vault-oidc-config"):
            self.execute_command([
                "kubectl", "delete", "job", job,
                "--namespace", self.namespace,
                "--ignore-not-found",
                "--kubeconfig", self.kube_config,
            ])

    def run(self):
        # Check if secret file exists
        if not os.path.exists(self.secret_file):
            raise FileNotFoundError(f"Secret file not found: {self.secret_file}")
        
        # Render HashiCorp Vault values files
        vault_context = {
            'chart_name': self.chart_name_hc_vault,
            'chart_repo': self.chart_repo_hc_vault,
            'chart_version': self.chart_version_hc_vault,
            'customer': self.customer,
            'customer_root_domain': self.customer_root_domain,
        }
        self.render_template(self.render_template_values_path_hc_vault, self.values_path_hc_vault, vault_context)
        self.render_template(self.render_template_values_extra_path_hc_vault, self.values_path_extra_hc_vault, vault_context)

        # Deploy HashiCorp Vault
        self.deploy_service(
            self.chart_repo_name_hc_vault,
            self.chart_repo_hc_vault,
            self.deployment_name_vault,
            self.chart_name_hc_vault,
            self.chart_version_hc_vault,
            self.namespace,
            self.values_path_hc_vault
        )
        self._refresh_secret_file_from_vault()
        self.deploy_extra_secrets(self.secret_file, self.namespace)

        # OIDC client settings for Job vault-oidc-config (waits for Keycloak).
        oidc_client_id, oidc_client_secret = self._get_vault_oidc_client()
        self._deploy_vault_oidc_secret(oidc_client_id, oidc_client_secret)

        # Jobs are immutable once created — delete so apply recreates them.
        self._reset_vault_config_jobs()

        # Deploy extra Kubernetes resources for Vault (init, auth, populator, OIDC)
        self.deploy_extra_service(self.values_path_extra_hc_vault, self.namespace)

        # Render and deploy External Secrets Operator
        operator_context = {
            'chart_name': self.chart_name,
            'chart_repo': self.chart_repo,
            'chart_version': self.chart_version,
            'namespace': self.namespace,
        }
        self.render_template(self.render_template_values_path, self.values_path, operator_context)
        self.render_template(self.render_template_values_extra_path, self.values_extra_path, operator_context)
        
        # Deploy External Secrets Operator
        self.deploy_service(
            self.chart_repo_name,
            self.chart_repo,
            self.deployment_name,
            self.chart_name,
            self.chart_version,
            self.namespace,
            self.values_path
        )

        self.deploy_extra_service(self.values_extra_path, self.namespace)

        self._wait_for_vault_config_jobs()

        # Metadata Collection
        app_version = self.get_deployed_app_version(self.deployment_name, self.namespace)
        deployment_record = {
            "customer": self.customer,
            "customer_main_domain": f"{self.customer}.{self.domain_name}",
            "deployment_environment": self.deployment_environment,
            "deployment_name": self.deployment_name,
            "chart_name": self.chart_name,
            "chart_version": self.chart_version,
            "app_name": self.app_name,
            "app_version": app_version,
            "deploy_date": datetime.now().strftime("%Y-%m-%d")
        }
        
        self.metadata_collector.add_deployment_record(deployment_record)
        return "Secret Manager and Operator deployed successfully"

    @classmethod
    def from_cli_args(cls, args):
        """Create a SecretManager instance from CLI arguments"""
        return cls(
            chart_version=args.chart_version,
            customer=args.customer,
            metadata_collector=args.metadata_collector,
            cluster_name=args.cluster_name,
            kube_config_path=args.kube_config_path,
            platform_environment=getattr(args, 'environment', None),
            hc_vault_chart_version=args.hc_vault_chart_version,
            namespace=args.namespace,
            domain_name=getattr(args, "domain_name", "fast2.dev"),
        )

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Secret Manager Deployment Tool",
        formatter_class=argparse.RawDescriptionHelpFormatter
    )

    # Required core arguments
    required_args = parser.add_argument_group('required core arguments')
    required_args.add_argument(
        '--customer',
        required=True,
        help='Customer tenant name (lowercase letters, numbers, and hyphens only)'
    )
    required_args.add_argument(
        '--chart_version',
        required=True,
        help='Chart version for the external-secrets operator'
    )

    # Optional arguments
    optional_args = parser.add_argument_group('optional arguments')
    optional_args.add_argument(
        '--cluster_name',
        help='Kubernetes cluster name (default: fast2dev-{customer}-platform)'
    )
    optional_args.add_argument(
        '--kube_config_path',
        help='Path to kubeconfig file (default: /tmp/{cluster_name}-kubeconfig.yaml)'
    )
    optional_args.add_argument(
        '--hc_vault_chart_version',
        help='HashiCorp Vault chart version'
    )
    optional_args.add_argument(
        '--namespace',
        default='vault',
        help='Kubernetes namespace for deployment (default: vault)'
    )
    optional_args.add_argument(
        '--domain_name',
        default='fast2.dev',
        help='Customer root DNS suffix (default: fast2.dev) — used for Keycloak/Vault OIDC URLs'
    )
    optional_args.add_argument(
        '--metadata_file',
        default='deployment_metadata.json',
        help='Path to metadata file (default: deployment_metadata.json)'
    )
    optional_args.add_argument(
        '--skip_metadata',
        action='store_true',
        help='Skip metadata collection (for CLI usage)'
    )

    # Parse arguments
    parser.add_argument('--environment', choices=ENVIRONMENTS, default=None, help='Platform environment used for sizing (production or development)')
    args = parser.parse_args()

    # Additional validation
    errors = []

    if not args.hc_vault_chart_version:
        errors.append("--hc_vault_chart_version is required")

    if errors:
        parser.error("\n".join(errors))

    try:
        # Create a simple metadata collector for CLI usage
        class SimpleMetadataCollector:
            def __init__(self, metadata_file):
                self.metadata_file = metadata_file
                self.deployment_records = []
                # Load existing records if file exists
                if os.path.exists(metadata_file):
                    try:
                        with open(metadata_file, 'r') as f:
                            self.deployment_records = json.load(f)
                    except json.JSONDecodeError:
                        print(f"Warning: Could not parse {metadata_file}, starting with empty records")
                        self.deployment_records = []
            
            def add_deployment_record(self, record):
                self.deployment_records.append(record)
                # Write to file
                with open(self.metadata_file, 'w') as f:
                    json.dump(self.deployment_records, f, indent=2)
                print(f"Deployment record added to {self.metadata_file}")
        
        # Use the appropriate metadata collector
        if args.skip_metadata:
            # Create a dummy metadata collector that does nothing
            class DummyMetadataCollector:
                def add_deployment_record(self, record):
                    print("Metadata collection skipped")
            
            metadata_collector = DummyMetadataCollector()
        else:
            # Use the simple file-based collector
            metadata_collector = SimpleMetadataCollector(args.metadata_file)
        
        # Add metadata collector to args for from_cli_args method
        args.metadata_collector = metadata_collector
        
        # Create manager instance using the CLI factory method
        manager = SecretManager.from_cli_args(args)
        result = manager.run()
        print("Execution Result:")
        print(result)
    except Exception as e:
        print("An error occurred during execution:")
        print(str(e))
        sys.exit(1)
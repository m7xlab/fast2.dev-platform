import subprocess
import os
from datetime import datetime
import json
import requests
import logging
import sys
import argparse
from pathlib import Path
from jinja2 import Environment, FileSystemLoader, TemplateNotFound, select_autoescape # type: ignore
from cli.state import vault_structure_path
from utils.environment_profiles import ENVIRONMENTS, resolve_environment, service_size

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger('idp_sso_manager_deployer')

class IdpSsoManager:
    def __init__(self, chart_version, customer, metadata_collector, cloud_provider, domain_name,
                 project_id=None, cluster_name=None, kube_config_path=None, 
                 namespace="sso-keycloak", dry_run=False, platform_environment=None, upgrade=False):
        self.upgrade = upgrade
        self.deployment_environment = "infrastructure"
        self.namespace = namespace
        self.customer = customer
        self.domain_name = domain_name
        self.cloud_provider = cloud_provider
        self.dry_run = dry_run
        self.platform_environment = resolve_environment(platform_environment, cloud_provider)
        self.size = service_size("idp_sso_manager", self.platform_environment)
        # Cloud Provider Specific
        try:
            if self.cloud_provider == "gcp":
                if project_id and project_id.strip():
                    self.project_id = project_id
                    logger.info(f"Using provided project_id: {self.project_id}")
                else:
                    self.project_id = f"fast2dev-{customer}"
                    logger.warning(f"No project_id provided, using default: {self.project_id}")
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                logger.info(f"Configured for GCP with project ID: {self.project_id}")
            elif self.cloud_provider == "aws":  # Leave for future clouds. Not supported yet
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                logger.info(f"Configured for AWS with cluster: {self.cluster_name}")
            elif self.cloud_provider == "azure":  # Leave for future clouds. Not supported yet
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                logger.info(f"Configured for Azure with cluster: {self.cluster_name}")
            elif self.cloud_provider == "self-managed":
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                logger.info(f"Configured for self-managed with cluster: {self.cluster_name}")
            else:
                raise ValueError(f"Unsupported cloud provider: {self.cloud_provider}")
        except Exception as e:
            logger.error(f"Error during cloud provider configuration: {str(e)}")
            raise

        self.metadata_collector = metadata_collector
        self.kube_config = kube_config_path if kube_config_path else f'/tmp/{self.cluster_name}-kubeconfig.yaml'
        
        self.secret_file = str(vault_structure_path(customer))
        if not os.path.exists(self.secret_file):
            raise FileNotFoundError(f"Secret file not found: {self.secret_file}")

        # Service specific
        self.chart_version = chart_version
        self.image_tag = self._load_image_tag()
        self.deployment_name = "idp-sso-manager"
        self.keycloak_service = f"svc/{self.deployment_name}-dataplatform-sso"
        self.chart_repo_name = "cloudpirates"
        self.chart_name = "oci://registry-1.docker.io/cloudpirates/keycloak"
        self.chart_repo = "https://charts.cloudpirates.com/cloudpirates"
        self.values_path = "charts/infra_services_charts/idp_sso_manager/values.yaml"
        self.render_template_values_path = "charts/infra_services_charts/idp_sso_manager/template_values.yaml"
        self.realm_template_path = "charts/infra_services_charts/idp_sso_manager/realm_template.json"
        self.realm_path = f"charts/infra_services_charts/idp_sso_manager/{self.customer}_realm.json"
        self.realm_secret_name = f"{self.deployment_name}-realm"
        self.customer_root_domain = f"{self.customer}.{self.domain_name}"
        self.ingress_host = f"login.{self.customer_root_domain}"
        
        # MetadataCollection
        self.app_name = self.chart_name.split('/')[1]
        
        # Validate template paths
        self._validate_template_paths()

    def _validate_template_paths(self):
        """Validate that all required template files exist"""
        required_paths = [
            self.render_template_values_path,
            self.realm_template_path
        ]
        for path in required_paths:
            template_path = Path(path)
            if not template_path.exists():
                logger.error(f"Template file not found: {template_path}")
                raise FileNotFoundError(f"Template file not found: {template_path}")
            logger.debug(f"Template file validated: {template_path}")

    def deploy_service(self, chart_repo_name, chart_repo, deployment_name, chart_name, chart_version, namespace, values_path):
        """Deploy a Helm chart service"""
        logger.info(f"Deploying {deployment_name} in namespace {namespace}")
        
        # Check if values file exists
        if not os.path.exists(values_path):
            logger.error(f"Values file not found: {values_path}")
            raise FileNotFoundError(f"Values file not found: {values_path}")
            
        try:
            # Formulate the Helm upgrade command properly as a list
            helm_command = [
                "helm", "upgrade", "-i", deployment_name, chart_name,
                "--version", chart_version,
                "--namespace", namespace,
                "--create-namespace",
                "--wait",
                "--values", values_path,
                "--kubeconfig", self.kube_config,
                "--timeout", "15m"
            ]
            self.execute_command(helm_command)
            logger.info(f"Successfully deployed {deployment_name} in namespace {namespace}")
        except Exception as e:
            logger.error(f"Failed to deploy {deployment_name}: {str(e)}")
            raise

    def get_deployed_app_version(self, deployment_name, namespace):
        """Get the deployed application version from Helm"""
        logger.info(f"Getting deployed version for {deployment_name} in namespace {namespace}")
        try:
            command = ["helm", "ls", "--deployed", "-f", deployment_name, "-n", namespace, "--kubeconfig", self.kube_config, "--output", "json"]
            result = self.execute_command(command)
            if result:
                # Parse JSON output
                deployments = json.loads(result)
                if deployments and isinstance(deployments, list) and len(deployments) > 0:
                    app_version = deployments[0].get('app_version', "Unknown")
                    logger.info(f"Found app version: {app_version}")
                    return app_version
                else:
                    logger.warning(f"No deployments found for {deployment_name}")
            return "No deployed version found"
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse Helm output as JSON: {str(e)}")
            return "Error parsing version"
        except Exception as e:
            logger.error(f"Error getting deployed version: {str(e)}")
            return "Error getting version"

    def execute_command(self, command):
        """Execute a shell command with proper error handling"""
        cmd_str = ' '.join(command)
        
        # Dry-run mode: show command without executing
        if self.dry_run:
            logger.info(f"[DRY-RUN] Would execute: {cmd_str}")
            print(f"[DRY-RUN] Would execute: {cmd_str}")
            return ""  # Return mock success
        
        logger.debug(f"Executing command: {cmd_str}")
        
        try:
            result = subprocess.run(command, check=True, capture_output=True, text=True)
            logger.debug(f"Command output: {result.stdout}")
            return result.stdout
        except subprocess.CalledProcessError as e:
            logger.error(f"Command failed: {cmd_str}")
            logger.error(f"Status code: {e.returncode}")
            logger.error(f"Output: {e.stdout}")
            logger.error(f"Error: {e.stderr}")
            raise Exception(f"Execution failed for command {cmd_str}: {e.stderr}")
        except Exception as e:
            logger.error(f"Unexpected error executing command {cmd_str}: {str(e)}")
            raise

    @staticmethod
    def _load_image_tag():
        config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'cli', 'config', 'infrastructure_services_config.json')
        with open(config_path) as f:
            config = json.load(f)
        return config['infrastructure_services']['9.0_idp_sso_manager']['image_tag']

    def render_values_file(self, database_name, database_username, root_username, replication_username, cloud_provider):
        """Render the values file from template"""
        logger.info("Rendering values file from template")
        try:
            context = {
                'chart_name': self.chart_name,
                'chart_repo': self.chart_repo,
                'chart_version': self.chart_version,
                'image_tag': self.image_tag,
                'ingress_host': self.ingress_host,
                'database': database_name,
                'username': database_username,
                'adminUser': root_username,
                'replicationUsername': replication_username,
                'cloud_provider': cloud_provider,
                'namespace': self.namespace,
                'realm_secret_name': self.realm_secret_name,
            }
            
            # Ensure output directory exists
            output_dir = os.path.dirname(self.values_path)
            if not os.path.exists(output_dir):
                logger.info(f"Creating output directory: {output_dir}")
                os.makedirs(output_dir, exist_ok=True)
                
            self.render_template(self.render_template_values_path, self.values_path, context)
            logger.info(f"Successfully rendered values file to {self.values_path}")
        except Exception as e:
            logger.error(f"Failed to render values file: {str(e)}")
            raise

    def render_realm_file(self, **client_configs):
        """Renders the realm configuration for Keycloak using the provided client details."""
        logger.info("Rendering realm file from template")
        try:
            # Log the client_configs to see what we're getting
            # logger.info("Client configs received:")
            # for key, value in client_configs.items():
            #     # Only log first few characters of sensitive values
            #     if 'secret' in key.lower():
            #         logger.info(f"{key}: {value[:5]}...")
            #     else:
            #         logger.info(f"{key}: {value}")

            context = {
                'realm_name': self.customer,
                'customer': self.customer,
                'customer_main_domain': self.customer_root_domain,
                **client_configs
            }
            
            # # Log the final context
            # logger.info("Final context for template:")
            # for key, value in context.items():
            #     if 'secret' in key.lower():
            #         logger.info(f"{key}: {value[:5]}...")
            #     else:
            #         logger.info(f"{key}: {value}")
            
            # Ensure output directory exists
            output_dir = os.path.dirname(self.realm_path)
            if not os.path.exists(output_dir):
                logger.info(f"Creating output directory: {output_dir}")
                os.makedirs(output_dir, exist_ok=True)
                
            self.render_template(self.realm_template_path, self.realm_path, context)
            logger.info(f"Successfully rendered realm file to {self.realm_path}")
            
            # Verify the file was created and has content
            if os.path.exists(self.realm_path):
                with open(self.realm_path, 'r') as f:
                    content = f.read()
                    logger.info(f"Realm file content length: {len(content)}")
                    logger.debug(f"Realm file content: {content}")
            else:
                logger.error(f"Realm file was not created at {self.realm_path}")
                
        except Exception as e:
            logger.error(f"Failed to render realm file: {str(e)}")
            raise

    def render_template(self, template_path, output_path, context):
        """Render a Jinja2 template to a file"""
        try:
            logger.debug(f"Rendering template {template_path} to {output_path}")
            env = Environment(autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False), loader=FileSystemLoader(os.path.dirname(template_path)))
            template = env.get_template(os.path.basename(template_path))
            
            # # Log template variables
            # logger.info("Template variables:")
            # for key, value in context.items():
            #     if 'secret' in key.lower():
            #         logger.info(f"{key}: {value[:5]}...")
            #     else:
            #         logger.info(f"{key}: {value}")
            
            output = template.render({**context, 'size': self.size, 'platform_environment': self.platform_environment})
            
            with open(output_path, 'w') as f:
                f.write(output)
            logger.debug("Template rendered successfully")
        except TemplateNotFound:
            logger.error(f"Template not found: {template_path}")
            raise FileNotFoundError(f"Template not found: {template_path}")
        except Exception as e:
            logger.error(f"Error rendering template {template_path}: {str(e)}")
            raise

    def get_secret_from_vault(self, secret_name, secret_path):
        """Retrieve the secret from the local vault JSON file."""
        # logger.info(f"Getting secret {secret_name} from local vault")
        try:
            with open(self.secret_file, 'r') as f:
                vault_data = json.load(f)
            
            # Navigate through the JSON structure based on the secret path
            current = vault_data
            for part in secret_path.strip('/').split('/'):
                if part not in current:
                    raise KeyError(f"Path {secret_path} not found in vault structure")
                current = current[part]
            
            if secret_name not in current:
                raise KeyError(f"Secret {secret_name} not found at path {secret_path}")
            
            return current[secret_name]
        except Exception as e:
            logger.error(f"Failed to get secret from local vault: {str(e)}")
            raise

    def _optional_vault_section(self, secret_path):
        """Return a vault section with unset values dropped, or {} when the path is missing."""
        with open(self.secret_file, 'r') as f:
            current = json.load(f)
        for part in secret_path.strip('/').split('/'):
            if not isinstance(current, dict) or part not in current:
                return {}
            current = current[part]
        if not isinstance(current, dict):
            return {}
        return {k: v for k, v in current.items() if v not in (None, "", "EMPTY", "None")}

    def _realm_extras(self):
        """Platform administrator and SMTP settings rendered into the realm."""
        extras = {}
        admin = self._optional_vault_section("/idp-sso/platform-admin/")
        if admin.get("username") and admin.get("password"):
            extras.update({
                'platform_admin_username': admin["username"],
                'platform_admin_email': admin.get("email", ""),
                'platform_admin_password': admin["password"],
            })
        smtp = self._optional_vault_section("/idp-sso/smtp-secrets/")
        if smtp.get("smtp_host"):
            port = str(smtp.get("smtp_port", "587"))
            username = smtp.get("smtp_username", "")
            extras.update({
                'smtp_host': smtp["smtp_host"],
                'smtp_port': port,
                'smtp_username': username,
                'smtp_password': smtp.get("password", ""),
                'smtp_from': username if "@" in username else f"no-reply@{self.customer_root_domain}",
                'smtp_starttls': port == "587",
                'smtp_ssl': port == "465",
            })
        return extras

    def apply_realm_secret(self):
        """Publish the rendered realm as the Secret Keycloak imports on first start."""
        if self.dry_run:
            logger.info(f"[DRY-RUN] Would apply Secret {self.realm_secret_name} in namespace {self.namespace}")
            return
        namespace = subprocess.run(
            ["kubectl", "create", "namespace", self.namespace, "--dry-run=client", "-o", "yaml",
             "--kubeconfig", self.kube_config],
            check=True, capture_output=True, text=True,
        ).stdout
        secret = subprocess.run(
            ["kubectl", "create", "secret", "generic", self.realm_secret_name,
             f"--from-file=realm.json={self.realm_path}", "--namespace", self.namespace,
             "--dry-run=client", "-o", "yaml", "--kubeconfig", self.kube_config],
            check=True, capture_output=True, text=True,
        ).stdout
        for manifest in (namespace, secret):
            result = subprocess.run(
                ["kubectl", "apply", "--server-side", "--force-conflicts", "-f", "-", "--kubeconfig", self.kube_config],
                input=manifest, capture_output=True, text=True,
            )
            if result.returncode != 0:
                raise RuntimeError(f"Failed to apply the Keycloak realm Secret: {result.stderr.strip()}")
        logger.info(f"Realm Secret {self.realm_secret_name} applied in namespace {self.namespace}")

    def store_credentials(self, username, password):
        """Return the generated root credentials."""
        return {
            'username': username,
            'password': password
        }

    def run(self):
        """Main execution method"""
        logger.info(f"Starting IDP SSO Manager deployment for customer: {self.customer}")
        try:
            # Get secrets from vault
            root_username = self.get_secret_from_vault(
                secret_name="adminUser",
                secret_path="/idp-sso/root-secrets/",
            )
            root_password = self.get_secret_from_vault(
                secret_name="adminPassword",
                secret_path="/idp-sso/root-secrets/",
            )
            database_name = self.get_secret_from_vault(
                secret_name="database",
                secret_path="/idp-sso/database-secrets/",
            )
            database_username = self.get_secret_from_vault(
                secret_name="username",
                secret_path="/idp-sso/database-secrets/",
            )
            replication_username = self.get_secret_from_vault(
                secret_name="replicationUsername",
                secret_path="/idp-sso/database-secrets/",
            )
            # Get client secrets and render realm
            client_configs = self._get_client_configs()
            self.render_realm_file(**client_configs, **self._realm_extras())
            self.apply_realm_secret()

            # Render and deploy
            self.render_values_file(database_name, database_username, root_username, replication_username, self.cloud_provider)
            self.deploy_service(
                chart_repo_name=self.chart_repo_name,
                chart_repo=self.chart_repo,
                deployment_name=self.deployment_name,
                chart_name=self.chart_name,
                chart_version=self.chart_version,
                namespace=self.namespace,
                values_path=self.values_path
            )
            self.reconcile_realm(root_username, root_password)

            # Metadata Collection
            app_version = self.get_deployed_app_version(self.deployment_name, self.namespace)
            deployment_record = {
                "customer": self.customer,
                "customer_main_domain": self.customer_root_domain,
                "deployment_environment": self.deployment_environment,
                "deployment_name": self.deployment_name,
                "chart_name": self.chart_name,
                "chart_version": self.chart_version,
                "app_name": self.app_name,
                "app_version": app_version,
                "deploy_date": datetime.now().strftime("%Y-%m-%d")
            }
            
            logger.info("Adding deployment record to metadata collector")
            self.metadata_collector.add_deployment_record(deployment_record)
            
            logger.info("IDP SSO Manager deployment completed successfully")
            return {
                "message": "IDP SSO Manager deployed successfully.",
                "credentials": self.store_credentials(root_username, root_password)
            }
            
        except Exception as e:
            logger.error(f"Deployment failed: {str(e)}")
            raise

    def reconcile_realm(self, admin_username, admin_password):
        """Add clients, protocol mappers, groups and group attributes new templates define."""
        from utils import keycloak_realm_reconcile as kc
        if self.dry_run:
            logger.info("[DRY-RUN] Would reconcile the Keycloak realm with the rendered template")
            return []
        with open(self.realm_path) as f:
            realm = json.load(f)
        realm_name = realm.get("realm", self.customer)
        try:
            api = kc.KeycloakAdmin(f"https://{self.ingress_host}", realm_name, admin_username, admin_password)
            changes = kc.reconcile_realm(api, realm)
        except requests.exceptions.ConnectionError as public_error:
            logger.warning(f"Keycloak at https://{self.ingress_host} is unreachable; using a port-forward through the cluster")
            try:
                with kc.port_forward(self.kube_config, self.namespace, self.keycloak_service, 80) as base_url:
                    api = kc.KeycloakAdmin(base_url, realm_name, admin_username, admin_password)
                    changes = kc.reconcile_realm(api, realm)
            except Exception as cluster_error:
                raise RuntimeError(
                    f"Cannot reach Keycloak to reconcile the realm: https://{self.ingress_host} failed "
                    f"({public_error}) and port-forward to {self.namespace}/{self.keycloak_service} "
                    f"failed ({cluster_error})") from cluster_error
        for change in changes:
            logger.info(f"Realm reconcile added {change}")
        if not changes:
            logger.info("Realm already matches the template")
        return changes

    def _get_client_configs(self):
        """Get all client configurations from the vault."""
        client_configs = {}
        
        # Define client configurations with their exact paths and redirect URLs
        clients = [
            ("data_cicd_workflows", "workflows", "/oauth2/callback", None),
            ("data_replication", "airbyte", "/oauth2/callback", None),
            ("data_streaming", "streaming", "/oauth2/callback", None),
            ("data_orchestration", "airflow", "/auth/oauth-authorized/Fast2.Dev-SSO", None),
            ("bi", "bi", "/*", None),
            ("data_governance", "datahub", "/callback/oidc", None),
            ("data_modeling", "ide", "/hub/oauth_callback", None),
            ("platform_monitoring", "monitoring", "/login/generic_oauth", None),
            ("platform_object_storage", "rustfs", "/rustfs/admin/v3/oidc/callback/default", None),
            ("stackgres", "stackgres", "/*", None),
            ("user_console", None, "/oidc/callback", None),
            # Vault UI via control-plane same-origin proxy (no public Vault ingress).
            ("secret_manager", None, "/ui/vault/auth/oidc/oidc/callback", None),
            ("data_cicd_ci", None, None, None),
        ]
        
        # Secret paths still use the original dash format
        client_paths = {
            "data_cicd_workflows": "data-cicd-workflows",
            "data_replication": "data-replication", 
            "data_streaming": "data-streaming",
            "data_orchestration": "data-orchestration",
            "bi": "bi",
            "data_governance": "data-governance",
            "data_modeling": "data-modeling",
            "platform_monitoring": "platform-monitoring",
            "platform_object_storage": "platform-object-storage",
            "stackgres": "stackgres",
            "user_console": "user-console",
            "secret_manager": "secret-manager",
            "data_cicd_ci": "data-cicd-ci",
        }
        
        logout_paths = {
            "data_cicd_workflows": "/logout",
            "data_replication": "/oauth2/sign_out",
            "data_streaming": "/oauth2/sign_out",
            "data_orchestration": "/auth/logout",
            "bi": "/logout/",
            "data_governance": "/logout",
            "data_modeling": "/hub/logout",
            "platform_monitoring": "/logout",
            "platform_object_storage": "/rustfs/console/",
        }

        # Template variable mappings - for cases where template uses different variable names
        template_var_mappings = {
            "data_cicd_workflows": "argo_workflows"  # Map data_cicd_workflows to argo_workflows
        }
        
        for client_name, domain_prefix, redirect_path, signout_path in clients:
            try:
                # Get the path name (with dashes) for vault lookup
                path_name = client_paths.get(client_name, client_name)
                
                # Get client ID and secret
                client_id = self.get_secret_from_vault(
                    secret_name="ClientID",
                    secret_path=f"/idp-sso/sso-clients-secrets/{path_name}/",
                )
                client_secret = self.get_secret_from_vault(
                    secret_name="ClientSecret",
                    secret_path=f"/idp-sso/sso-clients-secrets/{path_name}/",
                )
                
                # # Log the values being retrieved
                # logger.info(f"Processing client: {client_name}")
                # logger.info(f"Client ID retrieved: {client_id[:5] if client_id else 'None'}...")
                # logger.info(f"Client Secret retrieved: {client_secret[:5] if client_secret else 'None'}...")
                
                # Get template variable name (may be different from client_name)
                template_var_name = template_var_mappings.get(client_name, client_name)
                
                # Add client ID and secret to configs with template variable names
                client_configs[f"{template_var_name}_client_id"] = client_id
                client_configs[f"{template_var_name}_client_secret"] = client_secret
                
                # # Log what we're adding to client_configs
                # logger.info(f"Adding to client_configs with key: {template_var_name}_client_id")
                
                # Add redirect URL if domain prefix exists
                if domain_prefix:
                    redirect_url = f"https://{domain_prefix}.{self.customer_root_domain}{redirect_path}"
                    client_configs[f"{template_var_name}_redirect_url"] = redirect_url
                    # logger.info(f"Added redirect URL for {template_var_name}: {redirect_url}")
                    
                    if client_name in logout_paths:
                        client_configs[f"{template_var_name}_logout_url"] = (
                            f"https://{domain_prefix}.{self.customer_root_domain}{logout_paths[client_name]}"
                        )

                    if signout_path:
                        signout_url = f"https://{domain_prefix}.{self.customer_root_domain}{signout_path}"
                        client_configs[f"{template_var_name}_signout_redirect_url"] = signout_url
                        # logger.info(f"Added signout URL for {template_var_name}: {signout_url}")
                elif client_name == "user_console":
                    redirect_url = f"https://{self.customer_root_domain}{redirect_path}"
                    client_configs[f"{template_var_name}_redirect_url"] = redirect_url
                    client_configs[f"{template_var_name}_root_url"] = f"https://{self.customer_root_domain}"
                    # logger.info(f"Added URLs for {template_var_name}: {redirect_url}")
                elif client_name == "secret_manager":
                    # Control-plane hosts Vault UI at /ui (and legacy /api/vault-proxy).
                    root = f"https://{self.customer_root_domain}"
                    client_configs[f"{template_var_name}_root_url"] = root
                    client_configs[f"{template_var_name}_redirect_url"] = (
                        f"{root}/ui/vault/auth/oidc/oidc/callback"
                    )
                    client_configs[f"{template_var_name}_redirect_url_legacy"] = (
                        f"{root}/api/vault-proxy/ui/vault/auth/oidc/oidc/callback"
                    )

            except Exception as e:
                logger.error(f"Error processing client {client_name}: {str(e)}")
                raise
        
        # Log final configs
        logger.info("Final client configs:")
        for key in client_configs.keys():
            logger.info(f"Key present: {key}")
        
        return client_configs

    @classmethod
    def from_cli_args(cls, args):
        """Create an IdpSsoManager instance from CLI arguments"""
        logger.info("Creating IdpSsoManager instance from CLI arguments")
        return cls(
            chart_version=args.chart_version,
            customer=args.customer,
            metadata_collector=args.metadata_collector,
            project_id=args.project_id,
            cluster_name=args.cluster_name,
            kube_config_path=args.kube_config_path,
            platform_environment=getattr(args, 'environment', None),
            namespace=args.namespace,
            cloud_provider=args.cloud_provider,
            domain_name=args.domain_name
        )

if __name__ == "__main__":
    # Configure file logging if running as main script
    log_file = "idp_sso_manager_deployment.log"
    file_handler = logging.FileHandler(log_file)
    file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    logger.addHandler(file_handler)
    logger.info(f"Starting IDP SSO Manager deployment script, logging to {log_file}")
    
    parser = argparse.ArgumentParser(
        description="IDP SSO Manager Deployment Tool",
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
        help='Chart version for Keycloak'
    )
    required_args.add_argument(
        '--domain_name',
        required=True,
        help='Domain name for the customer'
    )
    required_args.add_argument(
        '--cloud_provider',
        required=True,
        choices=['gcp', 'aws', 'azure', 'self-managed'],
        help='Cloud provider where the cluster is running'
    )

    # Optional arguments
    optional_args = parser.add_argument_group('optional arguments')
    optional_args.add_argument(
        '--project_id',
        help='Cloud provider project ID (default: fast2dev-{customer} for GCP)'
    )
    optional_args.add_argument(
        '--cluster_name',
        help='Kubernetes cluster name (default: fast2dev-{customer}-platform)'
    )
    optional_args.add_argument(
        '--kube_config_path',
        help='Path to kubeconfig file (default: /tmp/{cluster_name}-kubeconfig.yaml)'
    )
    optional_args.add_argument(
        '--namespace',
        default='sso-keycloak',
        help='Kubernetes namespace for deployment (default: sso-keycloak)'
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
    optional_args.add_argument(
        '--debug',
        action='store_true',
        help='Enable debug logging'
    )

    # Parse arguments
    parser.add_argument('--environment', choices=ENVIRONMENTS, default=None, help='Platform environment used for sizing (production or development)')
    args = parser.parse_args()
    
    # Set debug level if requested
    if args.debug:
        logger.setLevel(logging.DEBUG)
        logger.debug("Debug logging enabled")

    try:
        logger.info(f"Deploying IDP SSO Manager for customer: {args.customer}")
        logger.info(f"Cloud provider: {args.cloud_provider}")
        logger.info(f"Domain name: {args.domain_name}")
        
        # Create a simple metadata collector for CLI usage
        class SimpleMetadataCollector:
            def __init__(self, metadata_file):
                self.metadata_file = metadata_file
                self.deployment_records = []
                if os.path.exists(metadata_file):
                    try:
                        with open(metadata_file, 'r') as f:
                            self.deployment_records = json.load(f)
                            logger.info(f"Loaded {len(self.deployment_records)} existing deployment records")
                    except json.JSONDecodeError:
                        logger.warning(f"Could not parse {metadata_file}, starting with empty records")
                        self.deployment_records = []
                else:
                    logger.info(f"Metadata file {metadata_file} not found, will create new file")
            
            def add_deployment_record(self, record):
                self.deployment_records.append(record)
                try:
                    # Ensure directory exists
                    os.makedirs(os.path.dirname(os.path.abspath(self.metadata_file)), exist_ok=True)
                    with open(self.metadata_file, 'w') as f:
                        json.dump(self.deployment_records, f, indent=2)
                    logger.info(f"Deployment record added to {self.metadata_file}")
                except Exception as e:
                    logger.error(f"Failed to write metadata to {self.metadata_file}: {str(e)}")

        # Use the appropriate metadata collector
        if args.skip_metadata:
            logger.info("Metadata collection is disabled")
            class DummyMetadataCollector:
                def add_deployment_record(self, record):
                    logger.info("Metadata collection skipped")
            metadata_collector = DummyMetadataCollector()
        else:
            logger.info(f"Using metadata file: {args.metadata_file}")
            metadata_collector = SimpleMetadataCollector(args.metadata_file)

        # Add metadata collector to args for from_cli_args method
        args.metadata_collector = metadata_collector

        # Create manager instance using the CLI factory method
        logger.info("Creating IdpSsoManager instance")
        manager = IdpSsoManager.from_cli_args(args)
        
        # Run the deployment
        logger.info("Starting deployment process")
        result = manager.run()
        
        logger.info("Execution Result: " + str(result))
        print("Execution Result:")
        print(result)
        
    except FileNotFoundError as e:
        logger.error(f"File not found error: {str(e)}")
        print(f"File not found error: {str(e)}")
        sys.exit(1)
    except ValueError as e:
        logger.error(f"Invalid value error: {str(e)}")
        print(f"Invalid value error: {str(e)}")
        sys.exit(1)
    except subprocess.CalledProcessError as e:
        logger.error(f"Command execution failed: {str(e)}")
        print(f"Command execution failed: {str(e)}")
        sys.exit(1)
    except Exception as e:
        logger.error(f"An unexpected error occurred: {str(e)}", exc_info=True)
        print(f"An unexpected error occurred: {str(e)}")
        sys.exit(1)
    finally:
        logger.info("IDP SSO Manager deployment script completed")

import subprocess
import os
from datetime import datetime
import json
import logging
import sys
import argparse
from pathlib import Path
from jinja2 import Environment, FileSystemLoader, TemplateNotFound, select_autoescape # type: ignore
import base64
from cli.state import vault_structure_path
from utils.helm_utils import add_or_keep_helm_repo
from utils.helm_utils import wait_for_pods_ready
from utils.environment_profiles import ENVIRONMENTS, resolve_environment, service_size

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger('data_orchestration_deployer')

class PlatformDataOrchestration:
    def __init__(self, chart_version, customer, metadata_collector, cloud_provider, domain_name, app_version,
                 project_id=None, cluster_name=None, kube_config_path=None,
                 namespace="data-orchestration", dry_run=False, platform_environment=None, state=None):
        self.deployment_environment = "data-services"
        self.cloud_provider = cloud_provider
        self.domain_name = domain_name
        self.state = state
        self.namespace = namespace
        self.customer = customer
        self.metadata_collector = metadata_collector
        self.app_version = app_version
        self.dry_run = dry_run
        self.platform_environment = resolve_environment(platform_environment, cloud_provider)
        self.size = service_size("data_orchestration", self.platform_environment)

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
                self.data_orchestration_k8s_sa = f"data-orchestration-k8s-sa@{self.project_id}.iam.gserviceaccount.com" if self.project_id else None
                self.data_orchestration_dbt_server_k8s_sa = f"dbt-sa@{self.project_id}.iam.gserviceaccount.com" if self.project_id else None
                logger.info(f"Configured for GCP with project ID: {self.project_id}")
            elif self.cloud_provider == "aws":
                self.project_id = None
                self.data_orchestration_k8s_sa = None
                self.data_orchestration_dbt_server_k8s_sa = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                logger.info(f"Configured for AWS with cluster: {self.cluster_name}")
            elif self.cloud_provider == "azure":
                self.project_id = None
                self.data_orchestration_k8s_sa = None
                self.data_orchestration_dbt_server_k8s_sa = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                logger.info(f"Configured for Azure with cluster: {self.cluster_name}")
            elif self.cloud_provider == "self-managed":
                self.project_id = None
                self.data_orchestration_k8s_sa = None
                self.data_orchestration_dbt_server_k8s_sa = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                logger.info(f"Configured for self-managed with cluster: {self.cluster_name}")
            else:
                raise ValueError(f"Unsupported cloud provider: {self.cloud_provider}")
        except Exception as e:
            logger.error(f"Error during cloud provider configuration: {str(e)}")
            raise
            
        # Set kubeconfig path after cluster_name is properly initialized
        self.kube_config = kube_config_path if kube_config_path else f'/tmp/{self.cluster_name}-kubeconfig.yaml'
        logger.info(f"Using kubeconfig: {self.kube_config}")
        
        # Check if kubeconfig exists
        if not os.path.exists(self.kube_config):
            logger.warning(f"Kubeconfig file not found at {self.kube_config}. Deployment may fail.")
        
        self.secret_file = str(vault_structure_path(customer))
        if not os.path.exists(self.secret_file):
            raise FileNotFoundError(f"Secret file not found: {self.secret_file}")

        # Service specific
        self.customer_root_domain = f"{self.customer}.{self.domain_name}"
        self.ingress_host = f"airflow.{self.customer_root_domain}"
        self.data_services_admin_email = f"root-fast2dev-airflow-admin@{self.customer_root_domain}"
        self.data_orchestration_basic_user_role = "Admin"
        self.data_orchestration_basic_user_name = "Administrator"
        self.data_orchestration_basic_user_last_name = "Data-Orchestrator"
        self.oauth_realm_url = f"https://login.{self.customer_root_domain}/realms/{self.customer}"
        self.oauth_callback_url = f"https://{self.ingress_host}/oauth2/callback"
        
        # Chart versions
        self.data_orchestration_chart_version = chart_version
        self.data_orchestration_app_version = self.app_version
        self.data_orchestration_image_tag = self._load_image_tag()
        
        # Deployment names
        self.data_orchestration_deployment_name = "data-orchestration"
        
        # Chart repositories
        self.data_orchestration_chart_repo_name = "apache-airflow"
        self.data_orchestration_chart_name = "apache-airflow/airflow"
        self.data_orchestration_chart_repo = "https://airflow.apache.org"

        # Values paths
        self.data_orchestration_values_path = "charts/data_services_charts/data_orchestration/values.yaml"
        self.data_orchestration_render_template_values_path = "charts/data_services_charts/data_orchestration/template_values.yaml"
        self.data_orchestration_extra_values_path = "charts/data_services_charts/data_orchestration/values_extra.yaml"
        self.data_orchestration_extra_render_template_values_path = "charts/data_services_charts/data_orchestration/template_values_extra.yaml"

        # Data Dbt Server
        self.data_dbt_server_chart_repo_name = "kube-core"
        self.data_dbt_server_chart_name = "kube-core/raw"
        self.data_dbt_server_chart_repo = "https://kube-core.github.io/helm-charts"
        self.data_dbt_server_chart_version = "0.1.1"
        self.data_dbt_server_values_path = "charts/data_services_charts/data_dbt_server/values.yaml"
        self.data_dbt_server_render_template_values_path = "charts/data_services_charts/data_dbt_server/template_values.yaml"
        self.data_dbt_server_deployment_name = "data-dbt-server-prerequisites"
        self.data_dbt_server_namespace = "data-dbt-server"


        # MetadataCollection
        self.app_name = self.data_orchestration_chart_name.split('/')[1]
        
        # Validate template paths
        self._validate_template_paths()


    def _dns_provider(self):
        state = getattr(self, "state", None)
        return (state.config.get("secrets_dns_provider") or "") if state is not None else ""
    def _validate_template_paths(self):
        """Validate that all required template files exist"""
        for path in (self.data_orchestration_render_template_values_path,
                     self.data_orchestration_extra_render_template_values_path):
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
                "--timeout", "30m",
                "--values", values_path,
                "--kubeconfig", self.kube_config
            ]
            self.execute_command(helm_command)
            logger.info(f"Successfully deployed {deployment_name} in namespace {namespace}")
        except Exception as e:
            logger.error(f"Failed to deploy {deployment_name}: {str(e)}")
            raise

    def deploy_extra_resources(self):
        """Deploy additional Kubernetes resources from extra values file"""
        logger.info(f"Deploying extra resources from {self.data_orchestration_extra_values_path} in namespace {self.namespace}")
        
        # Check if extra values file exists
        if not os.path.exists(self.data_orchestration_extra_values_path):
            logger.error(f"Extra values file not found: {self.data_orchestration_extra_values_path}")
            raise FileNotFoundError(f"Extra values file not found: {self.data_orchestration_extra_values_path}")
            
        try:
            kubectl_command = [
                "kubectl", "apply", "-f", self.data_orchestration_extra_values_path, 
                "--namespace", self.namespace,
                "--kubeconfig", self.kube_config
            ]
            self.execute_command(kubectl_command)
            logger.info(f"Successfully deployed extra resources in namespace {self.namespace}")
        except Exception as e:
            logger.error(f"Failed to deploy extra resources: {str(e)}")
            raise

    def _load_image_tag(self):
        config_path = os.path.join(os.path.dirname(__file__), '..', '..', '..', 'cli', 'config', 'data_services_config.json')
        with open(config_path) as f:
            config = json.load(f)
        return config['data_services']['5.0_data_orchestration'].get('image_tag', self.app_version)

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

    def execute_command(self, command, check=True, acceptable_statuses=(0,)):
        """Execute a shell command with proper error handling.

        Args:
            command: Command list to execute.
            check: If True (default), non-zero exit raises. If False, the exit status
                is ignored as long as it is in acceptable_statuses.
            acceptable_statuses: Tuple of exit statuses treated as success when
                check=False. Default (0,) means only exit 0 succeeds silently.
        """
        cmd_str = ' '.join(command)

        # Dry-run mode: show command without executing
        if self.dry_run:
            logger.info(f"[DRY-RUN] Would execute: {cmd_str}")
            print(f"[DRY-RUN] Would execute: {cmd_str}")
            return ""  # Return mock success

        logger.debug(f"Executing command: {cmd_str}")

        try:
            result = subprocess.run(command, check=False, capture_output=True, text=True)
            logger.debug(f"Command output: {result.stdout}")
            if check and result.returncode not in acceptable_statuses:
                logger.error(f"Command failed: {cmd_str}")
                logger.error(f"Status code: {result.returncode}")
                logger.error(f"Output: {result.stdout}")
                logger.error(f"Error: {result.stderr}")
                raise Exception(f"Execution failed for command {cmd_str}: {result.stderr}")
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

    def render_values_file(self, remote_base_log_folder, customer_git_repo, default_git_branch, keycloak_token_exchange_clients=""):
        """Render the data orchestration values file from template"""
        logger.info("Rendering data orchestration values file from template")
        try:

            context = {
                'chart_name': self.data_orchestration_chart_repo_name,
                'chart_repo': self.data_orchestration_chart_repo,
                'chart_version': self.data_orchestration_chart_version,
                'data_orchestration_app_version': self.data_orchestration_app_version,
                'data_orchestration_image_tag': self.data_orchestration_image_tag,
                'ingress_host': self.ingress_host,
                'data_orchestration_k8s_sa': self.data_orchestration_k8s_sa,
                'data_orchestration_dbt_server_k8s_sa': self.data_orchestration_dbt_server_k8s_sa,
                'oauth_realm_url': self.oauth_realm_url,
                'namespace': self.namespace,
                'remote_base_log_folder': remote_base_log_folder,
                'customer_dags_git_repo': customer_git_repo,
                'data_services_admin_email': self.data_services_admin_email,
                'data_orchestration_basic_user_name': self.data_orchestration_basic_user_name,
                'data_orchestration_basic_user_last_name': self.data_orchestration_basic_user_last_name,
                'data_orchestration_basic_user_role': self.data_orchestration_basic_user_role,
                'cloud_provider': self.cloud_provider,
                'dns_provider': self._dns_provider(),
                'customer': self.customer,
                'default_git_branch': default_git_branch,
                'keycloak_token_exchange_clients': keycloak_token_exchange_clients
            }
            
            # Ensure output directory exists
            output_dir = os.path.dirname(self.data_orchestration_values_path)
            if not os.path.exists(output_dir):
                logger.info(f"Creating output directory: {output_dir}")
                os.makedirs(output_dir, exist_ok=True)

            self.render_template(self.data_orchestration_render_template_values_path,
                                 self.data_orchestration_values_path, context)
            logger.info(f"Successfully rendered data orchestration values file to {self.data_orchestration_values_path}")
        except Exception as e:
            logger.error(f"Failed to render data orchestration values file: {str(e)}")
            raise

    def _ide_keycloak_client_id(self):
        """Keycloak client of the IDE (JupyterHub) whose user tokens may be exchanged for Airflow JWTs."""
        try:
            return self.get_secret_from_vault(
                secret_name="client_id",
                secret_path="/data-modeling/sso-clients-secrets/",
            ) or ""
        except Exception as e:
            logger.warning(f"IDE Keycloak client id not available, Airflow MCP token exchange limited to the Airflow client: {e}")
            return ""

    def render_extra_values_file(self, airflow_database_metadata_connection, airflow_redis_metadata_connection, cleanup_bucket=None):
        """Render the extra values file from template"""
        logger.info("Rendering extra values file from template")
        try:
            context = {
                'chart_name': self.data_orchestration_chart_repo_name,
                'chart_repo': self.data_orchestration_chart_repo,
                'chart_version': self.data_orchestration_chart_version,
                'namespace': self.namespace,
                'customer': self.customer,
                'domain_name': self.domain_name,
                'cloud_provider': self.cloud_provider,
                'dns_provider': self._dns_provider(),
                'data_orchestration_dbt_server_k8s_sa': self.data_orchestration_dbt_server_k8s_sa,
                'airflow_database_metadata_connection': airflow_database_metadata_connection,
                'airflow_redis_metadata_connection': airflow_redis_metadata_connection,
                'cleanup_bucket': cleanup_bucket or '',
            }
            
            # Ensure output directory exists
            output_dir = os.path.dirname(self.data_orchestration_extra_values_path)
            if not os.path.exists(output_dir):
                logger.info(f"Creating output directory: {output_dir}")
                os.makedirs(output_dir, exist_ok=True)

            self.render_template(self.data_orchestration_extra_render_template_values_path,
                                 self.data_orchestration_extra_values_path, context)
            logger.info(f"Successfully rendered extra values file to {self.data_orchestration_extra_values_path}")
        except Exception as e:
            logger.error(f"Failed to render extra values file: {str(e)}")
            raise
    
    def render_dbt_server_values_file(self):
        """Render the dbt server values file from template"""
        logger.info("Rendering dbt server values file from template")
        try:
            context = {
                'chart_name': self.data_dbt_server_chart_repo_name,
                'chart_repo': self.data_dbt_server_chart_repo,
                'chart_version': self.data_dbt_server_chart_version,
                'namespace': self.data_dbt_server_namespace,
                'customer': self.customer,
                'domain_name': self.domain_name,
                'cloud_provider': self.cloud_provider,
                'dns_provider': self._dns_provider()
            }
            
            # Ensure output directory exists
            output_dir = os.path.dirname(self.data_dbt_server_values_path)
            if not os.path.exists(output_dir):
                logger.info(f"Creating output directory: {output_dir}")
                os.makedirs(output_dir, exist_ok=True)
                
            self.render_template(self.data_dbt_server_render_template_values_path, self.data_dbt_server_values_path, context)
            logger.info(f"Successfully rendered dbt server values file to {self.data_dbt_server_values_path}")
        except Exception as e:
            logger.error(f"Failed to render dbt server values file: {str(e)}")
            raise

    def render_template(self, template_path, output_path, context):
        """Render a Jinja2 template to a file"""
        try:
            logger.debug(f"Rendering template {template_path} to {output_path}")
            env = Environment(autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False), loader=FileSystemLoader(os.path.dirname(template_path)))
            template = env.get_template(os.path.basename(template_path))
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

    def run(self):
        """Main execution method"""
        logger.info(f"Starting Platform Data Orchestration deployment for customer: {self.customer}")
        try:

            # Get secrets from vault
            remote_base_log_folder_bucketname = self.get_secret_from_vault(
                secret_name="bucket",
                secret_path="/data-orchestration/buckets-secrets/",
            )
            customer_git_repo_https = self.get_secret_from_vault(
                secret_name="data-orchestration-dag_repo_url",
                secret_path="/data-orchestration/git-secrets/",
            )
            
            default_git_branch = self.get_secret_from_vault(
                secret_name="GIT_BRANCH_MAIN",
                secret_path="/data-cicd-workflows/customer-cicd-variables/",
            )
            
            airflow_database_user = self.get_secret_from_vault(
                secret_name="username",
                secret_path="/data-orchestration/database-secrets/",
            )
            airflow_database_password = self.get_secret_from_vault(
                secret_name="password",
                secret_path="/data-orchestration/database-secrets/",
            )
            airflow_database_name = self.get_secret_from_vault(
                secret_name="database",
                secret_path="/data-orchestration/database-secrets/",
            )

            airflow_redis_password = self.get_secret_from_vault(
                secret_name="password",
                secret_path="/data-orchestration/cache-secrets/",
            )

            # git-sync v4 accepts scp-style SSH URLs directly: ssh://git@host/owner/repo.git
            # (no colon between host and owner). Accept vault values in https://, ssh://git@,
            # or git@ form and normalize to ssh://git@host/owner/repo.git.
            if customer_git_repo_https.startswith("https://"):
                tail = customer_git_repo_https[len("https://"):]
                customer_git_repo = "ssh://git@" + tail
            elif customer_git_repo_https.startswith("ssh://git@"):
                customer_git_repo = customer_git_repo_https
            elif customer_git_repo_https.startswith("git@"):
                tail = customer_git_repo_https[len("git@"):]
                customer_git_repo = "ssh://git@" + tail
            else:
                customer_git_repo = customer_git_repo_https
            remote_base_log_folder = f"s3://{remote_base_log_folder_bucketname}/airflow/logs/"

            airflow_database_metadata_connection = f"postgresql://{airflow_database_user}:{airflow_database_password}@fast2dev-global-psql.global-postgresql.svc.cluster.local:5432/{airflow_database_name}?sslmode=prefer"
            
            airflow_redis_metadata_connection = f"redis://:{airflow_redis_password}@data-orchestration-redis.{self.namespace}.svc.cluster.local:6379/0"

            
            # Render values files
            keycloak_token_exchange_clients = ",".join(
                c for c in (self._ide_keycloak_client_id(), "data-mcp-hub-fast2dev-data-platform", "user-console-fast2dev-data-platform") if c
            )
            self.render_values_file(remote_base_log_folder=remote_base_log_folder,customer_git_repo=customer_git_repo, default_git_branch=default_git_branch, keycloak_token_exchange_clients=keycloak_token_exchange_clients)
            self.render_extra_values_file(
                airflow_database_metadata_connection=base64.b64encode(airflow_database_metadata_connection.encode()).decode(),
                airflow_redis_metadata_connection=base64.b64encode(airflow_redis_metadata_connection.encode()).decode(),
                cleanup_bucket=remote_base_log_folder_bucketname,
            )

            self.render_dbt_server_values_file()

            # Deploy extra resources
            logger.info("Deploying extra resources")
            self.deploy_extra_resources()

            # Airflow 3 api-server mounts webserver_config.py from this ConfigMap
            # (apiServer.apiServerConfigConfigMapName). It is not part of the chart.
            self.execute_command([
                "kubectl", "apply",
                "-f", "charts/data_services_charts/data_orchestration/webserver-config/configmap.yaml",
                "--namespace", self.namespace,
                "--kubeconfig", self.kube_config,
            ])

            # migrate-database / create-user Jobs are plain resources (useHelmHooks:
            # false, required with `helm --wait`). Job specs are immutable, so remove
            # the finished ones before upgrading; the chart recreates them.
            for job in (f"{self.data_orchestration_deployment_name}-run-airflow-migrations",
                        f"{self.data_orchestration_deployment_name}-create-user"):
                if self.dry_run:
                    break
                subprocess.run(
                    ["kubectl", "delete", "job", job, "--namespace", self.namespace,
                     "--ignore-not-found", "--kubeconfig", self.kube_config],
                    capture_output=True, text=True,
                )

            # Deploy Data Orchestration
            logger.info("Deploying Data Orchestration")
            self.deploy_service(
                chart_repo_name=self.data_orchestration_chart_repo_name,
                chart_repo=self.data_orchestration_chart_repo,
                deployment_name=self.data_orchestration_deployment_name,
                chart_name=self.data_orchestration_chart_name,
                chart_version=self.data_orchestration_chart_version,
                namespace=self.namespace,
                values_path=self.data_orchestration_values_path
            )
            
            # Wait for Data Orchestration components (skip one-shot Jobs which finish Completed).
            # Both labels are checked because:
            # - Airflow chart <=1.16 (used by data_replication/airbyte etc.) labels pods with `airflow=<component>`
            # - Airflow chart >=1.22 (Airflow 3) labels pods with `component=<component>`
            # One of the two `kubectl wait` calls will match; the other returns exit 1 (no matching
            # resources) which is harmless. Exit 124 = kubectl wait timed out (e.g. triggerer-1 stuck
            # on a Multi-Attach PVC) — also tolerated so deployment doesn't hang.
            logger.info("Waiting for Data Orchestration components to be ready...")
            for component in ("api-server", "scheduler", "worker", "triggerer", "dag-processor", "webserver"):
                for label_selector in (f"component={component}", f"airflow={component}"):
                    # Only one label style matches per chart version (and e.g.
                    # "webserver" does not exist in Airflow 3) -- skip selectors
                    # with no pods instead of waiting for pods that never appear.
                    from utils.helm_utils import pods_exist
                    if not pods_exist(label_selector, self.namespace, self.kube_config):
                        continue
                    wait_for_pods_ready(
                        label_selector=label_selector,
                        namespace=self.namespace,
                        kubeconfig=self.kube_config,
                        timeout_seconds=300,
                    )

            # Deploy Data Dbt Server
            logger.info("Deploying Data Dbt Server")
            self.deploy_service(
                chart_repo_name=self.data_dbt_server_chart_repo_name,
                chart_repo=self.data_dbt_server_chart_repo,
                deployment_name=self.data_dbt_server_deployment_name,
                chart_name=self.data_dbt_server_chart_name,
                chart_version=self.data_dbt_server_chart_version,
                namespace=self.data_dbt_server_namespace,
                values_path=self.data_dbt_server_values_path
            )

            # Metadata Collection
            app_version_data_orchestration = self.get_deployed_app_version(self.data_orchestration_deployment_name, self.namespace)
            app_version = {
                "data_orchestration": app_version_data_orchestration,
                "fast2dev_data_orchestration": self.data_orchestration_app_version
            }
            deployment_record = {
                "customer": self.customer,
                "customer_main_domain": self.customer_root_domain,
                "deployment_environment": self.deployment_environment,
                "deployment_name": self.data_orchestration_deployment_name,
                "chart_name": self.data_orchestration_chart_name,
                "chart_version": self.data_orchestration_chart_version,
                "app_name": self.app_name,
                "app_version": app_version,
                "deploy_date": datetime.now().strftime("%Y-%m-%d")
            }
            
            logger.info("Adding deployment record to metadata collector")
            self.metadata_collector.add_deployment_record(deployment_record)
            logger.info("Platform Data Orchestration deployment completed successfully")
            return "Platform Data Orchestration deployed successfully"
            
        except Exception as e:
            logger.error(f"Deployment failed: {str(e)}")
            raise

    @classmethod
    def from_cli_args(cls, args):
        """Create a PlatformDataOrchestration instance from CLI arguments"""
        logger.info("Creating PlatformDataOrchestration instance from CLI arguments")
        return cls(
            chart_version=args.chart_version,
            app_version=args.app_version,
            customer=args.customer,
            metadata_collector=args.metadata_collector,
            cloud_provider=args.cloud_provider,
            domain_name=args.domain_name,
            platform_environment=getattr(args, 'environment', None),
        )

if __name__ == "__main__":
    # Configure file logging if running as main script
    log_file = "data_orchestration_deployment.log"
    file_handler = logging.FileHandler(log_file)
    file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    logger.addHandler(file_handler)
    logger.info(f"Starting Platform Data Orchestration deployment script, logging to {log_file}")
    
    parser = argparse.ArgumentParser(
        description="Platform Data Orchestration Deployment Tool",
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
        help='Chart version for Data Orchestration'
    )
    required_args.add_argument(
        '--app_version',
        required=True,
        help='Application version for Data Orchestration'
    )
    required_args.add_argument(
        '--cloud_provider',
        required=True,
        choices=['gcp', 'aws', 'azure', 'self-managed'],
        help='Cloud provider where the cluster is running'
    )
    required_args.add_argument(
        '--domain_name',
        required=True,
        help='Domain name for the customer'
    )

    # Optional arguments
    optional_args = parser.add_argument_group('optional arguments')
    optional_args.add_argument(
        '--project_id',
        help='Cloud provider project ID (default: fast2dev-{customer})'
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
        default='data-orchestration',
        help='Kubernetes namespace for deployment (default: data-orchestration)'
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
        logger.info(f"Deploying Platform Data Orchestration for customer: {args.customer}")
        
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
        logger.info("Creating PlatformDataOrchestration instance")
        manager = PlatformDataOrchestration.from_cli_args(args)
        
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
        logger.info("Platform Data Orchestration deployment script completed")

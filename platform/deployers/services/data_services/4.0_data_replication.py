import subprocess
import os
from datetime import datetime
import json
import logging
import sys
import argparse
from pathlib import Path
from jinja2 import Environment, FileSystemLoader, TemplateNotFound, select_autoescape # type: ignore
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
logger = logging.getLogger('data_replication_deployer')

class PlatformDataReplication:
    def __init__(self, chart_version, customer, metadata_collector, cloud_provider, domain_name,
                 project_id=None, cluster_name=None, kube_config_path=None, region=None,
                 namespace="data-replication", data_replication_default_destination_type=None,
                 app_version=None, oauth_chart_version=None, dry_run=False, platform_environment=None, state=None):
        self.deployment_environment = "data-services"
        self.cloud_provider = cloud_provider
        self.domain_name = domain_name
        self.state = state
        self.namespace = namespace
        self.customer = customer
        self.metadata_collector = metadata_collector
        self.region = region
        self.dry_run = dry_run
        self.platform_environment = resolve_environment(platform_environment, cloud_provider)
        self.size = service_size("data_replication", self.platform_environment)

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
                self.data_replication_k8s_sa = f"data-replication-k8s-sa@{self.project_id}.iam.gserviceaccount.com" if self.project_id else None
                logger.info(f"Configured for GCP with project ID: {self.project_id}")
            elif self.cloud_provider == "aws":
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                self.data_replication_k8s_sa = None
                logger.info(f"Configured for AWS with cluster: {self.cluster_name}")
            elif self.cloud_provider == "azure":
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                self.data_replication_k8s_sa = None
                logger.info(f"Configured for Azure with cluster: {self.cluster_name}")
            elif self.cloud_provider == "self-managed":
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                self.data_replication_k8s_sa = None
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
        
        # Validate cloud provider specific requirements
        if self.cloud_provider == "gcp" and not self.region:
            logger.warning("Region parameter is not provided for GCP. BigQuery will use default region 'europe-central2'")

        # Service specific
        self.customer_root_domain = f"{self.customer}.{self.domain_name}"
        self.ingress_host = f"airbyte.{self.customer_root_domain}"
        self.data_services_admin_email = f"admin@{self.customer_root_domain}"
        self.oauth_realm_url = f"https://login.{self.customer_root_domain}/realms/{self.customer}"
        self.oauth_auth_url = f"https://login.{self.customer_root_domain}/realms/{self.customer}/protocol/openid-connect/auth"
        self.oauth_certs_url = f"https://login.{self.customer_root_domain}/realms/{self.customer}/protocol/openid-connect/certs"
        self.oauth_token_url = f"https://login.{self.customer_root_domain}/realms/{self.customer}/protocol/openid-connect/token"
        self.oauth_callback_url = f"https://{self.ingress_host}/oauth2/callback"
        
        # Chart versions
        self.data_replication_chart_version = chart_version
        self.data_replication_app_version = app_version if app_version else ""
        self.data_replication_oauth_chart_version = oauth_chart_version if oauth_chart_version else "10.7.4"
        
        # Deployment names
        self.data_replication_deployment_name = "data-replication"
        self.data_replication_oauth_deployment_name = "data-replication-oauth"
        self.data_replication_metrics_deployment_name = "data-replication-metrics-collector"
        self.data_replication_metrics_chart_name = "charts/data_services_charts/data_replication/airbyte_chart/airbyte-metrics-fast2dev-ddp"
        self.data_replication_metrics_chart_version = "1.0.0"
        self.data_replication_metrics_values_path = "charts/data_services_charts/data_replication/metrics_values.yaml"
        self.data_replication_metrics_render_template_values_path = "charts/data_services_charts/data_replication/template_metrics_values.yaml"
        
        # Chart repositories
        self.data_replication_chart_repo_name = "airbyte"
        self.data_replication_chart_name = "charts/data_services_charts/data_replication/airbyte_chart/airbyte"
        self.data_replication_chart_repo = "https://airbytehq.github.io/helm-charts"
        
        self.data_replication_oauth_chart_repo_name = "oauth2-proxy"
        self.data_replication_oauth_chart_name = "oauth2-proxy/oauth2-proxy"
        self.data_replication_oauth_chart_repo = "https://oauth2-proxy.github.io/manifests"
        
        # Values paths
        self.data_replication_values_path = "charts/data_services_charts/data_replication/values.yaml"
        self.data_replication_render_template_values_path = "charts/data_services_charts/data_replication/template_values.yaml"
        self.data_replication_oauth_values_path = "charts/data_services_charts/data_replication/oauth2proxy_values.yaml"
        self.data_replication_oauth_render_template_values_path = "charts/data_services_charts/data_replication/template_oauth2proxy_values.yaml"
        
        # Additional configuration
        self.data_replication_default_destination_type = data_replication_default_destination_type
        self.data_replication_service_base_api_url = f"http://{self.data_replication_deployment_name}-airbyte-server-svc.{self.namespace}.svc.cluster.local:8001/api/public"
        self.data_replication_service_base_webapp_url = f"http://{self.data_replication_deployment_name}-airbyte-webapp-svc.{self.namespace}.svc.cluster.local"

        # MetadataCollection
        # chart_name is a local path; app name is "airbyte".
        self.app_name_data_replication = "airbyte"
        self.app_name_data_replication_oauth = self.data_replication_oauth_chart_name.split('/')[1]
        self.app_name = {
            "data_replication": self.app_name_data_replication,
            "data_replication_oauth": self.app_name_data_replication_oauth
        }
        self.chart_name = {
            "data_replication": self.data_replication_chart_name,
            "data_replication_oauth": self.data_replication_oauth_chart_name
        }
        self.chart_version = {
            "data_replication": self.data_replication_chart_version,
            "data_replication_oauth": self.data_replication_oauth_chart_version
        }

        # Validate template paths
        self._validate_template_paths()

    def _validate_template_paths(self):
        """Validate that all required template files exist"""
        required_paths = [
            self.data_replication_render_template_values_path,
            self.data_replication_oauth_render_template_values_path,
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
            resolved_chart_path = chart_name
            is_local_chart = os.path.isdir(resolved_chart_path)
            if not is_local_chart:
                add_or_keep_helm_repo(chart_repo_name, chart_repo)
                self.execute_command(["helm", "repo", "update", chart_repo_name])
            helm_command = ["helm", "upgrade", "-i", deployment_name, resolved_chart_path]
            if not is_local_chart:
                helm_command += ["--version", chart_version]
            helm_command += [
                "--namespace", namespace,
                "--create-namespace",
                "--server-side=false",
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

    def render_data_replication_values_file(self, data_replication_db_username, data_replication_db_name, data_replication_default_destination_type):
        """Render the data replication values file from template"""
        logger.info("Rendering data replication values file from template")
        try:
            context = {
                'chart_name': self.data_replication_chart_repo_name,
                'chart_repo': self.data_replication_chart_repo,
                'chart_version': self.data_replication_chart_version,
                'data_replication_k8s_sa': self.data_replication_k8s_sa,
                'username': data_replication_db_username,
                'database': data_replication_db_name,
                'app_version': self.data_replication_app_version,
                'namespace': self.namespace,
                'cloud_provider': self.cloud_provider,
                'customer': self.customer,
                'data_replication_default_destination_type': data_replication_default_destination_type,
                'gcp_project_region': self.region if self.region else "europe-central2",
                'gcp_project_id': self.project_id,
                'dns_provider': getattr(self.state, 'config', {}).get('secrets_dns_provider') if self.state else None,
                'ingress_host': self.ingress_host,
            }
            template_path = self.data_replication_render_template_values_path
            values_path = self.data_replication_values_path
            output_dir = os.path.dirname(values_path)
            if not os.path.exists(output_dir):
                logger.info(f"Creating output directory: {output_dir}")
                os.makedirs(output_dir, exist_ok=True)
            self.render_template(template_path, values_path, context)
            logger.info(f"Successfully rendered data replication values file to {values_path}")
        except Exception as e:
            logger.error(f"Failed to render data replication values file: {str(e)}")
            raise

    def render_data_replication_metrics_values_file(self):
        """Render the values file of the Airbyte metrics exporter"""
        logger.info("Rendering Data Replication metrics values file from template")
        try:
            context = {
                'namespace': self.namespace,
            }
            self.render_template(
                self.data_replication_metrics_render_template_values_path,
                self.data_replication_metrics_values_path,
                context,
            )
        except Exception as e:
            logger.error(f"Failed to render data replication metrics values file: {str(e)}")
            raise

    def render_data_replication_oauth_values_file(self, data_replication_default_destination_type):
        """Render the OAuth values file from template"""
        logger.info("Rendering OAuth values file from template")
        try:
            context = {
                'chart_name': self.data_replication_oauth_chart_repo_name,
                'chart_repo': self.data_replication_oauth_chart_repo,
                'chart_version': self.data_replication_oauth_chart_version,
                'oauth_auth_url': self.oauth_auth_url,
                'oauth_realm_url': self.oauth_realm_url,
                'oauth_certs_url': self.oauth_certs_url,
                'oauth_token_url': self.oauth_token_url,
                'oauth_callback_url': self.oauth_callback_url,
                'customer_root_domain': self.customer_root_domain,
                'ingress_host': self.ingress_host,
                'namespace': self.namespace,
                'data_services_admin_email': self.data_services_admin_email,
                'customer': self.customer,
                'data_replication_k8s_sa': self.data_replication_k8s_sa,
                'data_replication_service_base_api_url': self.data_replication_service_base_api_url,
                'data_replication_service_base_webapp_url': self.data_replication_service_base_webapp_url,
                'data_replication_default_destination_type': data_replication_default_destination_type,
                'gcp_project_region': self.region if self.region else "europe-central2",
                'gcp_project_id': self.project_id,
                'cloud_provider': self.cloud_provider,
                'dns_provider': getattr(self.state, 'config', {}).get('secrets_dns_provider') if self.state else None,
            }
            # Ensure output directory exists
            output_dir = os.path.dirname(self.data_replication_oauth_values_path)
            if not os.path.exists(output_dir):
                logger.info(f"Creating output directory: {output_dir}")
                os.makedirs(output_dir, exist_ok=True)
            self.render_template(self.data_replication_oauth_render_template_values_path, self.data_replication_oauth_values_path, context)
            logger.info(f"Successfully rendered OAuth values file to {self.data_replication_oauth_values_path}")
        except Exception as e:
            logger.error(f"Failed to render OAuth values file: {str(e)}")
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

    def _wait_for_secrets(self, names, timeout_seconds=300, poll_interval=5):
        """Block until the given K8s Secrets exist (created by ExternalSecrets)."""
        if self.dry_run:
            return
        import time as _time
        deadline = _time.monotonic() + timeout_seconds
        missing = list(names)
        while _time.monotonic() < deadline:
            missing = [
                n for n in names
                if subprocess.run(
                    ["kubectl", "get", "secret", n, "-n", self.namespace,
                     "--kubeconfig", self.kube_config],
                    capture_output=True, text=True,
                ).returncode != 0
            ]
            if not missing:
                logger.info(f"Secrets ready: {', '.join(names)}")
                return
            logger.info(f"Waiting for secrets: {', '.join(missing)}")
            _time.sleep(poll_interval)
        raise RuntimeError(
            f"Secrets not created after {timeout_seconds}s: {', '.join(missing)}. "
            f"Check ExternalSecrets in namespace {self.namespace} (kubectl get externalsecret)."
        )

    ENV_CONFIGMAP_SUFFIX = "-airbyte-env"
    ENV_READERS = ("server", "worker", "workload-api-server", "workload-launcher", "cron")

    def _env_config_fingerprint(self):
        """Content of the Airbyte env ConfigMap, or None when it does not exist yet."""
        if self.dry_run:
            return None
        result = subprocess.run(
            ["kubectl", "get", "configmap", f"{self.data_replication_deployment_name}{self.ENV_CONFIGMAP_SUFFIX}",
             "--namespace", self.namespace, "--kubeconfig", self.kube_config, "-o", "jsonpath={.data}"],
            capture_output=True, text=True,
        )
        return result.stdout if result.returncode == 0 else None

    def _restart_if_env_changed(self, before):
        """The chart has no config checksum on its pods, so env changes need a rollout restart."""
        if self.dry_run or before is None:
            return
        if self._env_config_fingerprint() == before:
            return
        deployments = [f"deployment/{self.data_replication_deployment_name}-{name}" for name in self.ENV_READERS]
        logger.info("Airbyte env config changed; restarting %s", ", ".join(deployments))
        self.execute_command(["kubectl", "rollout", "restart", *deployments,
                              "--namespace", self.namespace, "--kubeconfig", self.kube_config])

    def run(self):
        """Main execution method"""
        logger.info(f"Starting Platform Data Replication deployment for customer: {self.customer}")
        try:
            # Get secrets from vault
            logger.info("Retrieving database secrets from vault")
            data_replication_db_username = self.get_secret_from_vault(
                secret_name="username", 
                secret_path="/data-replication/database-secrets/",
            )
            data_replication_db_name = self.get_secret_from_vault(
                secret_name="database", 
                secret_path="/data-replication/database-secrets/",
            )

            if self.data_replication_default_destination_type:
                data_replication_default_destination_type = self.data_replication_default_destination_type
            else:
                data_replication_default_destination_type = self.get_secret_from_vault(
                    secret_name="DATA_WAREHOUSE_PLATFORM",
                    secret_path="/data-cicd-workflows/customer-cicd-variables/",
                )

            logger.info("Rendering Data Replication values file")
            self.render_data_replication_values_file(
                data_replication_db_username=data_replication_db_username,
                data_replication_db_name=data_replication_db_name,
                data_replication_default_destination_type=data_replication_default_destination_type,
            )
            replication_values_path = self.data_replication_values_path

            # ORDER MATTERS: the oauth2-proxy release carries the
            # ExternalSecrets (airbyte-postgresql, airbyte-global-rustfs-secrets,
            # SSO secrets) and the DB-init job. Airbyte's bootloader is a
            # pre-install hook that needs them, so install oauth/extras FIRST.
            logger.info("Rendering Data Replication OAuth values file")
            self.render_data_replication_oauth_values_file(
                data_replication_default_destination_type=data_replication_default_destination_type,
            )

            logger.info("Deploying Data Replication OAuth")
            if not self.dry_run:
                from utils.helm_utils import delete_finished_jobs
                delete_finished_jobs(["copy-postgresql-secret", "airbyte-db-schema-restore-job"], self.namespace, self.kube_config)
            self.deploy_service(
                chart_repo_name=self.data_replication_oauth_chart_repo_name,
                chart_repo=self.data_replication_oauth_chart_repo,
                deployment_name=self.data_replication_oauth_deployment_name,
                chart_name=self.data_replication_oauth_chart_name,
                chart_version=self.data_replication_oauth_chart_version,
                namespace=self.namespace,
                values_path=self.data_replication_oauth_values_path,
            )

            # Give External Secrets a moment to materialise the secrets Airbyte needs.
            self._wait_for_secrets(["airbyte-postgresql", "airbyte-global-rustfs-secrets"])

            logger.info("Deploying Data Replication")
            env_before = self._env_config_fingerprint()
            self.deploy_service(
                chart_repo_name=self.data_replication_chart_repo_name,
                chart_repo=self.data_replication_chart_repo,
                deployment_name=self.data_replication_deployment_name,
                chart_name=self.data_replication_chart_name,
                chart_version=self.data_replication_chart_version,
                namespace=self.namespace,
                values_path=replication_values_path,
            )
            self._restart_if_env_changed(env_before)

            # Wait for Data Replication long-running components (skip one-shot Jobs like bootloader
            # which finish as Completed and never satisfy condition=ready).
            logger.info("Waiting for Data Replication components to be ready...")
            for component in ("server", "worker", "temporal", "temporal-ui", "workload-api-server", "workload-launcher", "cron", "manifest-server"):
                wait_for_pods_ready(
                    label_selector=f"airbyte={component}",
                    namespace=self.namespace,
                    kubeconfig=self.kube_config,
                    timeout_seconds=300,
                )

            logger.info("Deploying Data Replication metrics exporter")
            self.render_data_replication_metrics_values_file()
            self.deploy_service(
                chart_repo_name=None,
                chart_repo=None,
                deployment_name=self.data_replication_metrics_deployment_name,
                chart_name=self.data_replication_metrics_chart_name,
                chart_version=self.data_replication_metrics_chart_version,
                namespace=self.namespace,
                values_path=self.data_replication_metrics_values_path,
            )

            app_version = self.get_deployed_app_version(self.data_replication_deployment_name, self.namespace)
            deployment_record = {
                "customer": self.customer,
                "customer_main_domain": self.customer_root_domain,
                "deployment_environment": self.deployment_environment,
                "deployment_name": self.data_replication_deployment_name,
                "chart_name": self.chart_name,
                "chart_version": self.chart_version,
                "app_name": self.app_name,
                "app_version": app_version,
                "deploy_date": datetime.now().strftime("%Y-%m-%d"),
            }
            logger.info("Adding deployment record to metadata collector")
            self.metadata_collector.add_deployment_record(deployment_record)
            logger.info("Platform Data Replication deployment completed successfully")
            return "Platform Data Replication deployed successfully"

        except Exception as e:
            logger.error(f"Data Replication deployment halted: {e}")
            raise
        finally:
            logger.info("Data Replication run() attempt complete")

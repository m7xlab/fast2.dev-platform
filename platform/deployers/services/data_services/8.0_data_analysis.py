import subprocess
import os
from datetime import datetime
import json
import logging
import sys
import argparse
from pathlib import Path
from jinja2 import Environment, FileSystemLoader, TemplateNotFound, select_autoescape
from cli.state import vault_structure_path
from utils.helm_utils import add_or_keep_helm_repo
from utils.helm_utils import wait_for_pods_ready
from utils.environment_profiles import ENVIRONMENTS, resolve_environment, service_size

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler()
    ]
)
logger = logging.getLogger('data_analysis_deployer')

class DataAnalysisDeployer:
    def __init__(self, chart_version, customer, metadata_collector, cloud_provider, domain_name,
                 project_id=None, cluster_name=None, kube_config_path=None,
                 namespace="data-analysis", app_version=None, bi_system="lightdash", dry_run=False, platform_environment=None, dwh_type=None):
        self.deployment_environment = "data-services"
        self.cloud_provider = cloud_provider
        self.dwh_type = (dwh_type or '').lower()
        self.state = None
        self.domain_name = domain_name
        self.namespace = namespace
        self.customer = customer
        self.metadata_collector = metadata_collector
        self.chart_version = chart_version
        self.app_version = app_version
        self.bi_system = bi_system
        self.dry_run = dry_run
        self.platform_environment = resolve_environment(platform_environment, cloud_provider)
        self.size = service_size("data_analysis", self.platform_environment)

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
                self.bi_data_k8s_sa = f"bi-data-k8s-sa@{self.project_id}.iam.gserviceaccount.com"
                logger.info(f"Configured for GCP with project ID: {self.project_id}")
            elif self.cloud_provider == "aws":
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                self.bi_data_k8s_sa = None
                logger.info(f"Configured for AWS with cluster: {self.cluster_name}")
            elif self.cloud_provider == "azure":
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                self.bi_data_k8s_sa = None
                logger.info(f"Configured for Azure with cluster: {self.cluster_name}")
            elif self.cloud_provider == "self-managed":
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                self.bi_data_k8s_sa = None
                logger.info(f"Configured for self-managed with cluster: {self.cluster_name}")
            else:
                raise ValueError(f"Unsupported cloud provider: {self.cloud_provider}")
        except Exception as e:
            logger.error(f"Error during cloud provider configuration: {str(e)}")
            raise

        # Set kubeconfig path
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
        self.ingress_host = f"bi.{self.customer_root_domain}"
        self.bi_basic_user = "root-fast2dev-bi-admin"
        self.bi_basic_user_name = "Administrator"
        self.bi_basic_user_last_name = f"{self.customer}_Fast2.Dev"
        self.bi_admin_email = f"root-fast2dev-bi-admin@{self.customer_root_domain}"
        self.bi_smtp_mail_from = f"noreply@{self.customer_root_domain}"

        # OAuth URLs
        self.oauth_realm_url = f"https://login.{self.customer_root_domain}/realms/{self.customer}"
        self.oauth_real_well_known_url = f"{self.oauth_realm_url}/.well-known/openid-configuration"
        self.oauth_protocol_url = f"{self.oauth_realm_url}/protocol/"

        # S3 endpoint
        self.s3_endpoint = "http://object-storage-svc.global-object-storage.svc.cluster.local:9000"

        # Chart versions and paths
        self.data_analysis_chart_repo_name = "kube-core"
        self.data_analysis_chart_name = "kube-core/raw"
        self.data_analysis_chart_repo = "https://kube-core.github.io/helm-charts"
        self.data_analysis_chart_version = "0.1.1"

        # Data Analysis Deployment names
        self.data_analysis_deployment_name = "data-analysis-hub-extra"

        # Values paths
        self.data_analysis_values_path = "charts/data_services_charts/data_analysis/values.yaml"
        self.data_analysis_render_template_values_path = "charts/data_services_charts/data_analysis/template_values.yaml"
        self.bi_extra_values_path = self.data_analysis_values_path
        self.bi_extra_render_template_values_path = self.data_analysis_render_template_values_path
        
        # Initialize BI system specific variables
        self._initialize_bi_system()

        # Set app_name after BI system initialization
        self.app_name = self.chart_name.split('/')[1] if '/' in self.chart_name else self.chart_name

        # Validate template paths
        self._validate_template_paths()


    def _dns_provider(self):
        state = getattr(self, "state", None)
        return (state.config.get("secrets_dns_provider") or "") if state is not None else ""
    def _initialize_bi_system(self):
        """Initialize BI system specific variables"""
        if self.bi_system == "superset":
            self._initialize_superset()
        elif self.bi_system == "lightdash":
            self._initialize_lightdash()
        elif self.bi_system == "metabase":
            self._initialize_metabase()
        else:
            raise ValueError(f"Unsupported BI system: {self.bi_system}")

    def _initialize_superset(self):
        """Initialize Superset specific variables"""
        self.deployment_name = "data-analysis-hub"
        self.chart_repo_name = "superset"
        self.chart_name = "superset/superset"
        self.chart_repo = "https://apache.github.io/superset"
        self.values_path = "charts/data_services_charts/data_analysis/superset/values.yaml"
        self.render_template_values_path = "charts/data_services_charts/data_analysis/superset/template_values.yaml"

    def _initialize_lightdash(self):
        """Initialize Lightdash specific variables"""
        self.deployment_name = "data-analysis-hub"
        self.chart_repo_name = "lightdash"
        self.chart_name = "lightdash/lightdash"
        self.chart_repo = "https://lightdash.github.io/helm-charts"
        self.values_path = "charts/data_services_charts/data_analysis/lightdash/values.yaml"
        self.render_template_values_path = "charts/data_services_charts/data_analysis/lightdash/template_values.yaml"

    def _initialize_metabase(self):
        """Initialize Metabase specific variables"""
        self.deployment_name = "data-analysis-hub"
        self.chart_repo_name = "metabase"
        self.chart_name = "metabase/metabase"
        self.chart_repo = "https://pmint93.github.io/helm-charts"
        self.values_path = "charts/data_services_charts/data_analysis/metabase/values.yaml"
        self.render_template_values_path = "charts/data_services_charts/data_analysis/metabase/template_values.yaml"

    def _validate_template_paths(self):
        """Validate that all required template files exist"""
        required_paths = [
            self.render_template_values_path
        ]
        for path in required_paths:
            template_path = Path(path)
            if not template_path.exists():
                logger.error(f"Template file not found: {template_path}")
                raise FileNotFoundError(f"Template file not found: {template_path}")
            logger.debug(f"Template file validated: {template_path}")

    def deploy_service(self, chart_repo_name, chart_repo, deployment_name, chart_name, chart_version, namespace, values_path, timeout="30m"):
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
                "--timeout", timeout,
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

    def render_data_analysis_values_file(self, data_analysis_values_path, data_analysis_render_template_values_path, chart_name, chart_repo, chart_version, bi_smtp_host, bi_smtp_port, bi_smtp_user, bi_smtp_password, bi_cache_redis_password, bi_psql_username, bi_psql_database, bi_psql_repl_user_name, bi_psql_password, bi_psql_host, bi_psql_port, bi_cookie_secret, oauth_client_id, oauth_client_secret, oauth_client_secret_token, bi_basic_user, bi_basic_user_name, bi_basic_user_last_name, bi_admin_email, bi_admin_password, jwt_secret):
        """Render the Data Analysis values file from template"""
        logger.info("Rendering Data Analysis values file from template")
        try:
            context = {
                # Lightdash 
                'bi_system': self.bi_system,
                'data_analysis_deployment_name': self.deployment_name,
                'data_analysis_app_name': self.app_name,
                'data_analysis_app_version': self.app_version,
                'namespace': self.namespace,
                'customer': self.customer,
                'customer_root_domain': self.customer_root_domain,
                'domain_name': self.domain_name,
                'cloud_provider': self.cloud_provider,
                'dns_provider': self._dns_provider(),
                'dwh_type': self.dwh_type,
                'chart_name': chart_name,
                'chart_repo': chart_repo,
                'chart_version': chart_version,
                'ingress_host': self.ingress_host,
                'oauth_real_well_known_url': self.oauth_real_well_known_url,
                'oauth_protocol_url': self.oauth_protocol_url,
                'oauth_realm_url': self.oauth_realm_url,
                'bi_smtp_host': bi_smtp_host,
                'bi_smtp_port': bi_smtp_port,
                'bi_smtp_user': bi_smtp_user,
                'bi_smtp_password': bi_smtp_password,
                'bi_smtp_mail_from': self.bi_smtp_mail_from,
                'bi_cache_redis_password': bi_cache_redis_password,
                'bi_psql_username': bi_psql_username,
                'bi_psql_database': bi_psql_database,
                'bi_psql_repl_username': bi_psql_repl_user_name,
                'bi_psql_password': bi_psql_password,
                'bi_psql_host': bi_psql_host,
                'bi_psql_port': bi_psql_port,
                'bi_data_k8s_sa': self.bi_data_k8s_sa,
                'bi_cookie_secret': bi_cookie_secret,
                'oauth_client_id': oauth_client_id,
                'oauth_client_secret': oauth_client_secret,
                'oauth_client_secret_token': oauth_client_secret_token,
                'bi_basic_user': bi_basic_user,
                'bi_basic_user_name': bi_basic_user_name,
                'bi_basic_user_last_name': bi_basic_user_last_name,
                'bi_admin_email': bi_admin_email,
                'bi_admin_password': bi_admin_password,
                'bi_app_version': self.app_version,
                'jwt_secret': jwt_secret,
                's3_endpoint': self.s3_endpoint,
            }
            
            # Ensure output directory exists
            output_dir = os.path.dirname(data_analysis_values_path)
            if not os.path.exists(output_dir):
                logger.info(f"Creating output directory: {output_dir}")
                os.makedirs(output_dir, exist_ok=True)
            
            self.render_template(data_analysis_render_template_values_path, data_analysis_values_path, context)
            logger.info(f"Successfully rendered Data Analysis values file to {data_analysis_values_path}")
        except Exception as e:
            logger.error(f"Failed to render Data Analysis values file: {str(e)}")
            raise

    def render_extra_values_file(self, bi_psql_host=None, bi_psql_port=None):
        """Render the extra values file from template"""
        logger.info("Rendering extra values file from template")
        try:
            context = {
                'chart_name': self.data_analysis_chart_name,
                'chart_repo': self.data_analysis_chart_repo,
                'chart_version': self.data_analysis_chart_version,
                'namespace': self.namespace,
                'customer': self.customer,
                'domain_name': self.domain_name,
                'cloud_provider': self.cloud_provider,
                'dns_provider': self._dns_provider(),
                'data_analysis_deployment_name': self.data_analysis_deployment_name,
                'data_analysis_app_name': self.app_name,
                'data_analysis_app_version': self.app_version,
                'bi_system': self.bi_system,
                'customer_root_domain': self.customer_root_domain,
                'bi_psql_host': bi_psql_host,
                'bi_psql_port': bi_psql_port,
                'dwh_type': self.dwh_type,
            }
            
            # Ensure output directory exists
            output_dir = os.path.dirname(self.bi_extra_values_path)
            if not os.path.exists(output_dir):
                logger.info(f"Creating output directory: {output_dir}")
                os.makedirs(output_dir, exist_ok=True)
            
            self.render_template(self.bi_extra_render_template_values_path, self.bi_extra_values_path, context)
            logger.info(f"Successfully rendered extra values file to {self.bi_extra_values_path}")
        except Exception as e:
            logger.error(f"Failed to render extra values file: {str(e)}")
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
        """Retrieve the secret from the local vault JSON file"""
        try:
            with open(self.secret_file, 'r') as f:
                vault_data = json.load(f)
            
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
        logger.info(f"Starting Platform Data Analysis deployment for customer: {self.customer}")
        try:
            # Get secrets from vault
            logger.info("Retrieving secrets from vault")

            bi_smtp_host = self.get_secret_from_vault(
                secret_name="smtp_host",
                secret_path="/data-analysis/smtp-secrets/",
            )
            bi_smtp_port = self.get_secret_from_vault(
                secret_name="smtp_port",
                secret_path="/data-analysis/smtp-secrets/",
            )
            bi_smtp_user = self.get_secret_from_vault(
                secret_name="smtp_username",
                secret_path="/data-analysis/smtp-secrets/",
            )
            bi_smtp_password = self.get_secret_from_vault(
                secret_name="password",
                secret_path="/data-analysis/smtp-secrets/",
            )
            bi_cache_redis_password = self.get_secret_from_vault(
                secret_name="password",
                secret_path="/data-analysis/redis-secrets/",
            )
            bi_psql_username = self.get_secret_from_vault(
                secret_name="username",
                secret_path="/data-analysis/database-secrets/",
            )
            
            bi_psql_password = self.get_secret_from_vault(
                secret_name="password",
                secret_path="/data-analysis/database-secrets/",
            )

            bi_psql_database = self.get_secret_from_vault(
                secret_name="database",
                secret_path="/data-analysis/database-secrets/",
            )

            bi_psql_repl_user_name = self.get_secret_from_vault(
                secret_name="replicationUsername",
                secret_path="/data-analysis/database-secrets/",
            )
            
            bi_cookie_secret = self.get_secret_from_vault(
                secret_name="COOKIE_SECRET",
                secret_path="/data-analysis/sso-clients-secrets/",
            )

            oauth_client_id = self.get_secret_from_vault(
                secret_name="CLIENT_ID",
                secret_path="/data-analysis/sso-clients-secrets/",
            )

            oauth_client_secret = self.get_secret_from_vault(
                secret_name="CLIENT_SECRET",
                secret_path="/data-analysis/sso-clients-secrets/",
            )
            
                        # Get BI system specific secrets
            if self.bi_system == "superset":
                bi_admin_password = self.get_secret_from_vault(
                    secret_name="password",
                    secret_path="/data-analysis/superset/root-secrets/",
                )
                jwt_secret = self.get_secret_from_vault(
                    secret_name="SUPERSET_SECRET_KEY",
                    secret_path="/data-analysis/superset/root-secrets/",
                )
            elif self.bi_system == "metabase":
                jwt_secret = None
                bi_admin_password = self.get_secret_from_vault(
                    secret_name="METABASE_PASSWORD",
                    secret_path="/data-analysis/metabase/root-secrets/",
                )
            elif self.bi_system == "lightdash":
                jwt_secret = None
                bi_admin_password = self.get_secret_from_vault(
                    secret_name="adminPassword",
                    secret_path="/data-analysis/lightdash/root-secrets/",
                )
            else:
                raise ValueError(f"Unsupported BI system: {self.bi_system}")    


            bi_psql_host = "fast2dev-global-psql.global-postgresql.svc.cluster.local"

            bi_psql_port = "5432"

            oauth_client_secret_token = bi_cookie_secret

            logger.info("Rendering Data Analysis extra resources (vault bridges)")
            self.render_extra_values_file(bi_psql_host=bi_psql_host, bi_psql_port=bi_psql_port)
            self.deploy_service(
                chart_repo_name=self.data_analysis_chart_repo_name,
                chart_repo=self.data_analysis_chart_repo,
                deployment_name=self.data_analysis_deployment_name,
                chart_name=self.data_analysis_chart_name,
                chart_version=self.data_analysis_chart_version,
                namespace=self.namespace,
                values_path=self.data_analysis_values_path,
            )

            logger.info(f"Rendering {self.bi_system} values file")
            self.render_data_analysis_values_file(
                data_analysis_values_path=self.values_path,
                data_analysis_render_template_values_path=self.render_template_values_path,
                chart_name=self.chart_name,
                chart_repo=self.chart_repo,
                chart_version=self.chart_version,
                bi_smtp_host=bi_smtp_host,
                bi_smtp_port=bi_smtp_port,
                bi_smtp_user=bi_smtp_user,
                bi_smtp_password=bi_smtp_password,
                bi_cache_redis_password=bi_cache_redis_password,
                bi_psql_username=bi_psql_username,
                bi_psql_database=bi_psql_database,
                bi_psql_repl_user_name=bi_psql_repl_user_name,
                bi_psql_password=bi_psql_password,
                bi_psql_host=bi_psql_host,
                bi_psql_port=bi_psql_port,
                bi_cookie_secret=bi_cookie_secret,
                oauth_client_id=oauth_client_id,
                oauth_client_secret=oauth_client_secret,
                oauth_client_secret_token=oauth_client_secret_token,
                bi_basic_user=self.bi_basic_user,
                bi_basic_user_name=self.bi_basic_user_name,
                bi_basic_user_last_name=self.bi_basic_user_last_name,
                bi_admin_email=self.bi_admin_email,
                bi_admin_password=bi_admin_password,
                jwt_secret=jwt_secret,
            )

            logger.info(f"Deploying Data Analysis ({self.bi_system})")
            self.deploy_service(
                chart_repo_name=self.chart_repo_name,
                chart_repo=self.chart_repo,
                deployment_name=self.deployment_name,
                chart_name=self.chart_name,
                chart_version=self.chart_version,
                namespace=self.namespace,
                values_path=self.values_path,
                timeout="90m",
            )

            logger.info("Waiting for Data Analysis to be ready...")
            wait_for_pods_ready(
                label_selector="fast2dev=data-analysis-hub",
                namespace=self.namespace,
                kubeconfig=self.kube_config,
                timeout_seconds=600,
            )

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
                "bi_system": self.bi_system,
                "deploy_date": datetime.now().strftime("%Y-%m-%d"),
            }
            logger.info("Adding deployment record to metadata collector")
            self.metadata_collector.add_deployment_record(deployment_record)
            logger.info("Platform Data Analysis deployment completed successfully")
            return "Platform Data Analysis deployed successfully"

        except Exception as e:
            logger.error(f"Data Analysis deployment halted: {e}")
            raise
        finally:
            logger.info("Data Analysis run() attempt complete")


    @classmethod
    def from_cli_args(cls, args):
        """Create a DataAnalysisDeployer instance from CLI arguments"""
        return cls(
            chart_version=args.chart_version,
            customer=args.customer,
            metadata_collector=args.metadata_collector,
            cloud_provider=args.cloud_provider,
            domain_name=args.domain_name,
            project_id=getattr(args, "project_id", None),
            cluster_name=getattr(args, "cluster_name", None),
            kube_config_path=getattr(args, "kube_config_path", None),
            namespace=getattr(args, "namespace", "data-analysis"),
            app_version=getattr(args, "app_version", None),
            bi_system=getattr(args, "bi_system", "superset"),
            dry_run=getattr(args, "dry_run", False),
        )

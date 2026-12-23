import subprocess
import os
from datetime import datetime
import json
import logging
import sys
import argparse
import yaml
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
logger = logging.getLogger('data_cicd_workflows_deployer')

class PlatformDataCicdWorkflows:
    def __init__(self, chart_version, customer, metadata_collector, cloud_provider, domain_name,
                 project_id=None, cluster_name=None, kube_config_path=None,
                 namespace="data-cicd-workflows", dry_run=False, platform_environment=None, state=None,
                 app_version=None, bi_enabled=True):
        self.app_version = app_version
        self.bi_enabled = bool(bi_enabled)
        self.deployment_environment = "data-services"
        self.cloud_provider = cloud_provider
        self.domain_name = domain_name
        self.namespace = namespace
        self.customer = customer
        self.metadata_collector = metadata_collector
        self.dry_run = dry_run
        self.platform_environment = resolve_environment(platform_environment, cloud_provider)
        self.size = service_size("data_cicd_workflows", self.platform_environment)
        self.state = state
        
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
            elif self.cloud_provider == "aws":
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                logger.info(f"Configured for AWS with cluster: {self.cluster_name}")
            elif self.cloud_provider == "azure":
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
        self.chart_version = chart_version
        self.deployment_name = "data-cicd-workflows"
        self.chart_repo_name = "argo"
        self.chart_name = "argo/argo-workflows"
        self.chart_repo = "https://argoproj.github.io/argo-helm"
        self.values_path = "charts/data_services_charts/argo_workflows/values.yaml"
        self.render_template_values_path = "charts/data_services_charts/argo_workflows/template_values.yaml"
        self.workflow_templates_chart_path = "charts/data_services_charts/argo_workflows/workflow_templates"
        self.workflow_templates_values_path = "charts/data_services_charts/argo_workflows/workflow_templates/values.yaml"
        self.workflow_templates_deployment_name = "data-cicd-workflow-templates"
        self.allowed_image_prefixes = ("docker.io/m7xlab/fast2dev-",)
        
        self.customer_root_domain = f"{self.customer}.{self.domain_name}"
        self.ingress_host = f"workflows.{self.customer_root_domain}"
        self.oauth_end_point_host = f"https://login.{self.customer_root_domain}/realms/{self.customer}"
        self.oauth_redirect_url = f"https://{self.ingress_host}/oauth2/callback"

        # MetadataCollection
        self.app_name = self.chart_name.split('/')[1]
        
        # Validate template paths
        self._validate_template_paths()

    def _validate_template_paths(self):
        """Validate that all required template files exist"""
        required_paths = [
            self.render_template_values_path,
            f"{self.workflow_templates_chart_path}/Chart.yaml",
            self.workflow_templates_values_path,
        ]
        for path in required_paths:
            template_path = Path(path)
            if not template_path.exists():
                logger.error(f"Template file not found: {template_path}")
                raise FileNotFoundError(f"Template file not found: {template_path}")
            logger.debug(f"Template file validated: {template_path}")

    def _validate_runner_images(self):
        """Reject WorkflowTemplate images that are not fast2.dev images.

        The chart substitutes images.{runner,bi} into all 16 WorkflowTemplates, so a
        wrong image would break every pipeline step at runtime rather than at
        deploy time.
        """
        try:
            with open(self.workflow_templates_values_path) as f:
                images = (yaml.safe_load(f) or {}).get("images") or {}
        except Exception as e:
            raise ValueError(
                f"Could not read images from {self.workflow_templates_values_path}: {e}"
            )

        for name in ("runner", "bi"):
            repository = (images.get(name) or {}).get("repository")
            if not repository:
                continue
            if not repository.startswith(self.allowed_image_prefixes):
                raise ValueError(
                    f"Refusing to deploy WorkflowTemplates: images.{name}.repository "
                    f"'{repository}' is not under {', '.join(self.allowed_image_prefixes)}."
                )
            logger.debug(f"Validated images.{name}.repository: {repository}")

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
            logger.error(f"Failed to get deployed version: {str(e)}")
            return "Error getting version"

    def resolve_console_api_url(self, control_plane_namespace: str = "data-control-plane") -> str:
        """In-cluster URL of the control plane Service (release ``fast2dev-<customer>-control-plane``)."""
        return f"http://fast2dev-{self.customer}-control-plane.{control_plane_namespace}.svc.cluster.local"

    def deploy_workflow_templates(self):
        """Install the f2d-dbt-* WorkflowTemplates next to the Argo Workflows release."""
        logger.info("Deploying dbt CI/CD WorkflowTemplates")
        chart_path = self.workflow_templates_chart_path
        if not os.path.isdir(chart_path):
            raise FileNotFoundError(f"WorkflowTemplates chart not found: {chart_path}")
        self._validate_runner_images()
        console_api_url = self.resolve_console_api_url()
        helm_command = [
            "helm", "upgrade", "-i", self.workflow_templates_deployment_name, chart_path,
            "--namespace", self.namespace,
            "--wait",
            "--values", self.workflow_templates_values_path,
            "--set", f"settings.ARGO_UI_URL=https://{self.ingress_host}",
            "--set", f"settings.CONSOLE_API_URL={console_api_url}",
            "--set", f"settings.CONSOLE_OIDC_TOKEN_URL={self.oauth_end_point_host}/protocol/openid-connect/token",
            "--set", f"biEnabled={str(self.bi_enabled).lower()}",
            "--kubeconfig", self.kube_config,
        ]
        self.execute_command(helm_command)
        logger.info(
            "Successfully deployed dbt CI/CD WorkflowTemplates (CONSOLE_API_URL=%s)",
            console_api_url,
        )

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

    def render_values_file(self):
        """Render the values file from template"""
        logger.info("Rendering values file from template")
        try:
            context = {
                'chart_name': self.chart_name,
                'chart_repo': self.chart_repo,
                'chart_version': self.chart_version,
                'app_version': self.app_version,
                'ingress_host': self.ingress_host,
                'cloud_provider': self.cloud_provider,
                'customer': self.customer,
                'oauth_end_point_host': self.oauth_end_point_host,
                'oauth_redirect_url': self.oauth_redirect_url,
                # Drives the legacy self-managed + CoreDNS CA-trust
                # workaround (csi.cert-manager.io/mount-as: trusted-ca)
                # in template_values.yaml. For self-managed + PowerDNS /
                # external DNS the trust bundle is distributed
                # cluster-wide, so the per-pod volume mount is
                # unnecessary.
                'dns_provider': (
                    self.state.config.get('secrets_dns_provider')
                    if self.state is not None
                    else None
                ),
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

    def run(self):
        """Main execution method"""
        logger.info(f"Starting Platform Data CICD Workflows deployment for customer: {self.customer}")
        try:            
            # Render values files
            self.render_values_file()
            
            logger.info("Deploying Argo Workflows")
            self.deploy_service(
                chart_repo_name=self.chart_repo_name,
                chart_repo=self.chart_repo,
                deployment_name=self.deployment_name,
                chart_name=self.chart_name,
                chart_version=self.chart_version,
                namespace=self.namespace,
                values_path=self.values_path,
            )

            logger.info("Waiting for Argo Workflows to be ready...")
            wait_for_pods_ready(
                label_selector="fast2dev=cicd-workflows",
                namespace=self.namespace,
                kubeconfig=self.kube_config,
                timeout_seconds=600,
            )

            self.deploy_workflow_templates()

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
                "deploy_date": datetime.now().strftime("%Y-%m-%d"),
            }
            logger.info("Adding deployment record to metadata collector")
            self.metadata_collector.add_deployment_record(deployment_record)
            logger.info("Platform Data CICD Workflows deployment completed successfully")
            return "Platform Data CICD Workflows deployed successfully"

        except Exception as e:
            logger.error(f"Data CICD Workflows deployment halted: {e}")
            raise
        finally:
            logger.info("Data CICD Workflows run() attempt complete")


import subprocess
import time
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
from utils.helm_utils import wait_for_pods_ready, wait_for_endpoints_ready
from utils.environment_profiles import ENVIRONMENTS, resolve_environment, service_size

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger('cicd_workload_runner_deployer')


WEBHOOK_NOT_READY_MARKERS = ("failed calling webhook", "failed to call webhook", "connection refused")


def is_webhook_not_ready(error):
    text = str(error)
    return any(marker in text for marker in WEBHOOK_NOT_READY_MARKERS)


def deploy_with_webhook_retry(deploy, attempts=12, delay=10, sleep=time.sleep):
    for attempt in range(1, attempts + 1):
        try:
            return deploy()
        except Exception as e:
            if not is_webhook_not_ready(e) or attempt == attempts:
                raise
            logger.info("Runner webhook not serving yet (attempt %s/%s); retrying in %ss", attempt, attempts, delay)
            sleep(delay)

class Platformk8sGitRunner:
    def __init__(self, chart_version, customer, metadata_collector, cloud_provider, domain_name, git_provider=None,
                 git_runner_access_token=None, git_runner_private_key=None, git_repo=None,
                 git_provider_url=None, project_id=None, cluster_name=None, kube_config_path=None,
                 namespace="data-cicd-runners", dry_run=False, platform_environment=None):
        self.deployment_environment = "data-services"
        self.namespace = namespace
        self.customer = customer
        self.domain_name = domain_name
        self.cloud_provider = cloud_provider
        self.metadata_collector = metadata_collector
        self.dry_run = dry_run
        self.platform_environment = resolve_environment(platform_environment, cloud_provider)
        self.size = service_size("cicd_workload_runner", self.platform_environment)
        self.git_provider = git_provider
        self.git_repo = git_repo
        self.git_provider_url = git_provider_url if git_provider_url else self._extract_git_provider_url(git_repo) if git_repo else "https://gitlab.fast2.dev"
        self.git_runner_access_token = git_runner_access_token
        self.git_runner_private_key = git_runner_private_key
        self.full_domain_name = f"{customer}.{domain_name}"
        self.ingress_host = f"gitwebhook.{self.full_domain_name}"

        self.secret_file = str(vault_structure_path(customer))
        if not os.path.exists(self.secret_file):
            raise FileNotFoundError(f"Secret file not found: {self.secret_file}")
        
        # Chart configuration Global
        self.chart_version = chart_version
        self.deployment_name = "fast2dev-cicd-trigger-runner"
        self.values_path = "charts/data_services_charts/cicd_workload_runner/values.yaml"
        self.values_extra_path = "charts/data_services_charts/cicd_workload_runner/values_extra.yaml"

        # Extra values file chart configuration
        self.extra_chart_version = "0.1.1"
        self.extra_deployment_name = "fast2dev-cicd-trigger-runner-extra"
        self.extra_chart_repo_name = "kube-core"
        self.extra_chart_repo = "https://kube-core.github.io/helm-charts"
        self.extra_chart_name = "kube-core/raw"
        
        # Git Provider Specific
        if not self.git_provider:
            self.git_provider = self._detect_git_provider(self.git_provider_url)
            
        if self.git_provider == "fast2dev":
            self.chart_repo_name = "gitlab"
            self.chart_repo = "https://charts.gitlab.io/"
            self.chart_name = "gitlab/gitlab-runner"
            self.render_template_values_path = "charts/data_services_charts/cicd_workload_runner/gitlab/template_gitlab_values.yaml"
            self.render_template_values_extra_path = "charts/data_services_charts/cicd_workload_runner/gitlab/template_gitlab_values_extra.yaml"
        elif self.git_provider == "gitlab":
            self.chart_repo_name = "gitlab"
            self.chart_repo = "https://charts.gitlab.io/"
            self.chart_name = "gitlab/gitlab-runner"
            self.render_template_values_path = "charts/data_services_charts/cicd_workload_runner/gitlab/template_gitlab_values.yaml"
            self.render_template_values_extra_path = "charts/data_services_charts/cicd_workload_runner/gitlab/template_gitlab_values_extra.yaml"
        elif self.git_provider == "github":
            self.chart_repo_name = "github"
            self.chart_repo = "https://actions-runner-controller.github.io/actions-runner-controller"
            self.chart_name = "github/actions-runner-controller"
            self.render_template_values_path = "charts/data_services_charts/cicd_workload_runner/github/template_github_values.yaml"
            self.render_template_values_extra_path = "charts/data_services_charts/cicd_workload_runner/github/template_github_values_extra.yaml"
        elif self.git_provider in ("gitea", "bitbucket"):
            raise NotImplementedError(
                f"CI/CD runner for '{self.git_provider}' is planned but not implemented yet; "
                "the deployment repository works with it, use GitHub or GitLab for the runner for now."
            )
        else:
            raise ValueError(f"Unsupported git provider: {self.git_provider}")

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
        
        # MetadataCollection
        self.app_name = self.chart_name.split('/')[1]
        
        # Validate template paths
        self._validate_template_paths()

    def _validate_template_paths(self):
        """Validate that all required template files exist"""
        required_paths = [
            self.render_template_values_path,
            self.render_template_values_extra_path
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
            # Properly add and update the Helm repo
            add_or_keep_helm_repo(chart_repo_name, chart_repo)
            self.execute_command(["helm", "repo", "update", chart_repo_name])
            
            # Formulate the Helm upgrade command properly as a list
            helm_command = [
                "helm", "upgrade", "-i", deployment_name, chart_name,
                "--version", chart_version,
                "--namespace", namespace,
                "--create-namespace",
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

    def render_values_file(self, git_runner_token, git_runner_private_key, git_repo):
        """Render the values file from template"""
        logger.info("Rendering values file from template")
        try:
            context = {
                'chart_name': self.chart_name,
                'chart_repo': self.chart_repo,
                'chart_version': self.chart_version,
                'git_runner_token': git_runner_token,
                'git_runner_private_key': git_runner_private_key,
                'git_provider_url': self.git_provider_url,
                'ingress_host': self.ingress_host,
                'git_repo': git_repo,
                'domain_name': self.domain_name,
                'cloud_provider': self.cloud_provider
            }
            
            logger.info(f"Using git provider URL: {self.git_provider_url}")
            
            # Ensure output directory exists
            output_dir = os.path.dirname(self.values_path)
            if not os.path.exists(output_dir):
                logger.info(f"Creating output directory: {output_dir}")
                os.makedirs(output_dir, exist_ok=True)
            
            self.render_template(self.render_template_values_path, self.values_path, context)
            self.render_template(self.render_template_values_extra_path, self.values_extra_path, context)
            logger.info("Successfully rendered values files")
        except Exception as e:
            logger.error(f"Failed to render values file: {str(e)}")
            raise

    def render_template(self, template_path, output_path, context):
        """Render a template file with the given context"""
        try:
            logger.debug(f"Rendering template {template_path} to {output_path}")
            env = Environment(autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False), loader=FileSystemLoader(os.path.dirname(template_path)))
            template = env.get_template(os.path.basename(template_path))
            output = template.render({**context, 'size': self.size, 'platform_environment': self.platform_environment})
            with open(output_path, 'w') as f:
                f.write(output)
            logger.debug("Template rendered successfully")
        except TemplateNotFound as e:
            logger.error(f"Template not found: {e}")
            raise
        except Exception as e:
            logger.error(f"Error rendering template {template_path}: {str(e)}")
            raise

    def run(self):
        """Main execution method"""
        logger.info(f"Starting CICD Workload Runner deployment for customer: {self.customer}")
        try:
            # Get secrets from vault
            if self.git_runner_access_token:
                git_runner_token = self.git_runner_access_token
            else:
                # Get git runner token from vault
                git_runner_token = self.get_secret_from_vault(
                    secret_name="RUNNER-REGISTRATION-TOKEN",
                    secret_path="/data-platform-runner/ci-access-tokens/",
                )

            if self.git_runner_private_key:
                git_runner_private_key = self.git_runner_private_key
            else:
                # Get git runner private key from vault
                git_runner_private_key = self.get_secret_from_vault(
                    secret_name="private",
                    secret_path="/data-platform-runner/ssh-keys-data-model-repo/",
                )
            
            if self.git_repo:
                git_repo = self.git_repo
            else:
                # Get git repo from vault
                git_repo = self.get_secret_from_vault(
                    secret_name="data_repo_url",
                    secret_path="/data-platform-runner/git_provider_repo_urls/",
                )
                
            # Update git provider URL based on the repository URL
            self.git_provider_url = self._extract_git_provider_url(git_repo)
            
            # Extract the repository name from the URL, remove http://, https://, and .git
            if self.git_provider == "github":
                # For GitHub (including Enterprise), extract the path after the domain
                # Remove protocol and .git suffix, then extract the path
                clean_url = git_repo.replace("http://", "").replace("https://", "").replace(".git", "")
                # Split by '/' and remove the domain part, keep the rest as org/repo
                url_parts = clean_url.split("/")
                if len(url_parts) >= 3:
                    git_repo_extact = "/".join(url_parts[1:])  # Skip domain, keep org/repo
                else:
                    git_repo_extact = clean_url
            else:
                git_repo_extact = git_repo.split("/")[-1].replace("http://", "").replace("https://", "").replace(".git", "")

            # Render and deploy
            self.render_values_file(git_runner_token=git_runner_token, git_runner_private_key=git_runner_private_key, git_repo=git_repo_extact)
            
            # Deploy service
            logger.info("Deploying CICD workload runner service")
            self.deploy_service(
                chart_repo_name=self.chart_repo_name,
                chart_repo=self.chart_repo,
                deployment_name=self.deployment_name,
                chart_name=self.chart_name,
                chart_version=self.chart_version,
                namespace=self.namespace,
                values_path=self.values_path
            )

            # Deploy extra resources
            if self.git_provider == "github":
                wait_for_pods_ready(
                    label_selector="fast2dev=cicd-workload-runner",
                    namespace=self.namespace,
                    kubeconfig=self.kube_config,
                    timeout_seconds=300,
                )
                # The RunnerDeployment in the extra chart is guarded by the
                # actions-runner-controller admission webhook. A Ready controller pod does
                # not guarantee the webhook Service endpoint is serving yet, so applying the
                # RunnerDeployment immediately races it and fails with "connection refused".
                # Wait for the webhook endpoint to carry a ready address first.
                wait_for_endpoints_ready(
                    service_name=f"{self.deployment_name}-actions-runner-controller-webhook",
                    namespace=self.namespace,
                    kubeconfig=self.kube_config,
                    timeout_seconds=180,
                )
                logger.info("Deploying CICD workload runner extra resources")
                # A ready endpoint still does not mean the webhook server listens on 9443,
                # so retry while the admission webhook refuses connections.
                deploy_with_webhook_retry(lambda: self.deploy_service(
                    chart_repo_name=self.extra_chart_repo_name,
                    chart_repo=self.extra_chart_repo,
                    deployment_name=self.extra_deployment_name,
                    chart_name=self.extra_chart_name,
                    chart_version=self.extra_chart_version,
                    namespace=self.namespace,
                    values_path=self.values_extra_path
                ))

            # Metadata Collection
            app_version = self.get_deployed_app_version(self.deployment_name, self.namespace)
            deployment_record = {
                "customer": self.customer,
                "customer_main_domain": self.full_domain_name,
                "deployment_environment": self.deployment_environment,
                "deployment_name": self.deployment_name,
                "chart_name": self.chart_name,
                "chart_version": self.chart_version,
                "app_name": self.app_name,
                "app_version": app_version,
                "deploy_date": datetime.now().strftime("%Y-%m-%d"),
                "domain_name": self.domain_name,
                "cloud_provider": self.cloud_provider,
            }

            logger.info("Adding deployment record to metadata collector")
            self.metadata_collector.add_deployment_record(deployment_record)
            logger.info("CICD Workload Runner deployment completed successfully")
            return "CICD Workload Runner deployed successfully"

        except Exception as e:
            logger.error(f"Deployment failed: {str(e)}")
            raise

    @classmethod
    def from_cli_args(cls, args):
        """Create an instance from CLI arguments."""
        return cls(
            chart_version=args.chart_version,
            customer=args.customer,
            metadata_collector=args.metadata_collector,
            cloud_provider=args.cloud_provider,
            domain_name=args.domain_name,
            git_runner_access_token=args.git_runner_token,
            git_runner_private_key=args.git_runner_private_key,
            git_repo=args.git_repo,
            git_provider=args.git_provider,
            git_provider_url=args.git_url,
            project_id=args.project_id,
            cluster_name=args.cluster_name,
            kube_config_path=args.kube_config_path,
            platform_environment=getattr(args, 'environment', None),
            namespace=args.namespace
        )

    def _extract_git_provider_url(self, git_repo_url):
        """Extract the git provider URL from the git repository URL."""
        if not git_repo_url:
            return "https://gitlab.fast2.dev"

        url = git_repo_url.replace(".git", "")

        if url.startswith("http://") or url.startswith("https://"):
            parts = url.split("/")
            if len(parts) >= 3:
                return f"{parts[0]}//{parts[2]}"

        return "https://gitlab.fast2.dev"

    def _detect_git_provider(self, git_provider_url):
        """Detect the git provider based on the provider URL."""
        if not git_provider_url:
            return "fast2dev"

        url = git_provider_url.lower()

        if "gitlab" in url:
            return "gitlab"
        elif "github" in url:
            return "github"
        elif "gitea" in url:
            return "gitea"
        elif "bitbucket" in url:
            return "bitbucket"
        else:
            return "fast2dev"


def main():
    parser = argparse.ArgumentParser(
        description="CICD Workload Runner Deployment Tool",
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
        help='Chart version for CICD Workload Runner'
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
        default='data-cicd-runners',
        help='Kubernetes namespace for deployment (default: data-cicd-runners)'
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

    # Git-specific arguments
    git_args = parser.add_argument_group('git configuration')
    git_args.add_argument(
        '--git_provider',
        default='fast2dev',
        choices=['fast2dev', 'github', 'gitlab', 'gitea', 'bitbucket'],
        help='Git provider to use (default: fast2dev)'
    )
    git_args.add_argument(
        '--git_repo',
        help='Git repository URL (optional, will be retrieved from vault if not provided)'
    )
    git_args.add_argument(
        '--git_url',
        help='Git provider URL (optional, will be extracted from git_repo if not provided)'
    )
    git_args.add_argument(
        '--git_runner_token',
        help='Git runner token (optional, will be retrieved from vault if not provided)'
    )
    git_args.add_argument(
        '--git_runner_private_key',
        help='Git runner private key (optional, will be retrieved from vault if not provided)'
    )

    parser.add_argument('--environment', choices=ENVIRONMENTS, default=None, help='Platform environment used for sizing (production or development)')
    args = parser.parse_args()
    
    # Set debug logging if requested
    if args.debug:
        logger.setLevel(logging.DEBUG)
        logger.debug("Debug logging enabled")
    
    # Create metadata collector based on skip_metadata flag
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
    
    try:
        # Initialize the CICD Workload Runner
        logger.info(f"Initializing CICD Workload Runner for customer {args.customer}")
        runner = Platformk8sGitRunner.from_cli_args(args)
        
        # Deploy the CICD Workload Runner
        logger.info("Starting CICD Workload Runner deployment")
        result = runner.run()
        logger.info("CICD Workload Runner deployment completed successfully")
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
        logger.error(f"Deployment failed: {str(e)}")
        if args.debug:
            logger.exception("Detailed error information:")
        print(f"Deployment failed: {str(e)}")
        sys.exit(1)

if __name__ == "__main__":
    main()

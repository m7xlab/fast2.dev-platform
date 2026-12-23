import subprocess
import os
import time
from datetime import datetime
import json
import logging
import sys
import argparse
from pathlib import Path
from jinja2 import Environment, FileSystemLoader, TemplateNotFound, select_autoescape  # type: ignore
from cli.state import vault_structure_path
from utils.helm_utils import add_or_keep_helm_repo
from utils.helm_utils import wait_for_pods_ready
from utils.environment_profiles import ENVIRONMENTS, resolve_environment, service_size

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger('object_storage_deployer')


class PlatformObjectStorage:
    def __init__(
        self,
        chart_version,
        customer,
        metadata_collector,
        cloud_provider,
        domain_name,
        object_storage_class,
        project_id=None,
        cluster_name=None,
        kube_config_path=None,
        namespace="global-object-storage",
        dry_run=False, platform_environment=None,
    ):
        self.deployment_environment = "data-services"
        self.cloud_provider = cloud_provider
        self.domain_name = domain_name
        self.namespace = namespace
        self.customer = customer
        self.metadata_collector = metadata_collector
        self.dry_run = dry_run
        self.platform_environment = resolve_environment(platform_environment, cloud_provider)
        self.size = service_size("object_storage", self.platform_environment)
        self.object_storage_class = object_storage_class

        try:
            if self.cloud_provider == "gcp":
                self.project_id = (
                    project_id if project_id and project_id.strip()
                    else f"fast2dev-{customer}"
                )
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                logger.info(f"Configured for GCP with project ID: {self.project_id}")
            elif self.cloud_provider in ("aws", "azure", "self-managed"):
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                logger.info(f"Configured for {self.cloud_provider} with cluster: {self.cluster_name}")
            else:
                raise ValueError(f"Unsupported cloud provider: {self.cloud_provider}")
        except Exception as e:
            logger.error(f"Error during cloud provider configuration: {str(e)}")
            raise

        self.kube_config = kube_config_path if kube_config_path else f"/tmp/{self.cluster_name}-kubeconfig.yaml"
        logger.info(f"Using kubeconfig: {self.kube_config}")

        if not os.path.exists(self.kube_config):
            logger.warning(f"Kubeconfig file not found at {self.kube_config}. Deployment may fail.")

        self.secret_file = str(vault_structure_path(customer))
        if not os.path.exists(self.secret_file):
            raise FileNotFoundError(f"Secret file not found: {self.secret_file}")

        self.chart_version = chart_version
        self.deployment_name = "object-storage"
        self.chart_repo_name = "rustfs"
        self.chart_name = "rustfs/rustfs"
        self.chart_repo = "https://charts.rustfs.com"
        self.values_path = "charts/data_services_charts/object_storage_operator/values.yaml"
        self.render_template_values_path = (
            "charts/data_services_charts/object_storage_operator/template_values.yaml"
        )

        self.customer_root_domain = f"{self.customer}.{self.domain_name}"
        self.console_ingress_host = f"rustfs.{self.customer_root_domain}"
        self.s3_ingress_host = f"s3.{self.customer_root_domain}"

        self.app_name = self.chart_name.split('/')[1]
        self._validate_template_paths()

    def _validate_template_paths(self):
        """Validate that all required template files exist."""
        required_paths = [self.render_template_values_path]
        for path in required_paths:
            template_path = Path(path)
            if not template_path.exists():
                logger.error(f"Template file not found: {template_path}")
                raise FileNotFoundError(f"Template file not found: {template_path}")
            logger.debug(f"Template file validated: {template_path}")

    def _check_storage_class_exists(self):
        """Pre-flight: user-supplied SC must exist; patch reclaimPolicy to Delete so uninstall cleans up PVCs."""
        if self.dry_run:
            logger.info(f"[DRY-RUN] Would verify + patch StorageClass '{self.object_storage_class}'")
            return
        result = subprocess.run(
            [
                "kubectl", "get", "sc", self.object_storage_class,
                "--kubeconfig", self.kube_config,
                "-o", "jsonpath={.metadata.name}",
            ],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            # On managed clouds the chart itself creates this StorageClass
            # (extraManifests in template_values.yaml), so it is expected to
            # be missing before the first install.
            chart_emitted = {
                "gcp": "standard-rwo-xfs",
                "aws": "gp3-xfs",
                "azure": "managed-csi-premium",
            }.get(self.cloud_provider)
            if chart_emitted and self.object_storage_class == chart_emitted:
                logger.info(
                    f"StorageClass '{self.object_storage_class}' not present yet; "
                    f"the chart will create it for {self.cloud_provider}"
                )
                return
            raise RuntimeError(
                f"StorageClass '{self.object_storage_class}' not found on cluster. "
                f"For {self.cloud_provider}, either pre-provision it or use the chart-created "
                f"default ({chart_emitted or 'none for self-managed'}). stderr: {result.stderr.strip()}"
            )
        patch = subprocess.run(
            [
                "kubectl", "patch", "sc", self.object_storage_class,
                "--kubeconfig", self.kube_config,
                "-p", '{"reclaimPolicy":"Delete"}',
                "--type", "merge",
            ],
            capture_output=True, text=True,
        )
        if patch.returncode == 0:
            logger.info(f"StorageClass '{self.object_storage_class}' validated; reclaimPolicy patched to Delete")
        else:
            logger.warning(f"Could not patch reclaimPolicy: {patch.stderr.strip()}")

    def deploy_service(self, chart_repo_name, chart_repo, deployment_name, chart_name, chart_version, namespace, values_path):
        """Deploy a Helm chart service."""
        logger.info(f"Deploying {deployment_name} in namespace {namespace}")
        if not os.path.exists(values_path):
            logger.error(f"Values file not found: {values_path}")
            raise FileNotFoundError(f"Values file not found: {values_path}")
        try:
            add_or_keep_helm_repo(chart_repo_name, chart_repo)
            self.execute_command(["helm", "repo", "update", chart_repo_name])
            helm_command = [
                "helm", "upgrade", "-i", deployment_name, chart_name,
                "--version", chart_version,
                "--namespace", namespace,
                "--create-namespace",
                "--wait",
                "--timeout", "15m0s",
                "--values", values_path,
                "--kubeconfig", self.kube_config,
            ]
            self.execute_command(helm_command)
            logger.info(f"Successfully deployed {deployment_name} in namespace {namespace}")
        except Exception as e:
            logger.error(f"Failed to deploy {deployment_name}: {str(e)}")
            raise
        except Exception as e:
            logger.error(f"Failed to deploy {deployment_name}: {str(e)}")
            raise

    def get_deployed_app_version(self, deployment_name, namespace):
        """Get the deployed application version from Helm."""
        logger.info(f"Getting deployed version for {deployment_name} in namespace {namespace}")
        try:
            command = [
                "helm", "ls", "--deployed", "-f", deployment_name,
                "-n", namespace, "--kubeconfig", self.kube_config, "--output", "json",
            ]
            result = self.execute_command(command)
            if result:
                deployments = json.loads(result)
                if deployments and isinstance(deployments, list) and deployments:
                    return deployments[0].get('app_version', "Unknown")
            return "No deployed version found"
        except (json.JSONDecodeError, Exception) as e:
            logger.error(f"Error getting deployed version: {str(e)}")
            return "Error getting version"

    def execute_command(self, command):
        """Execute a shell command with proper error handling."""
        cmd_str = ' '.join(command)
        if self.dry_run:
            logger.info(f"[DRY-RUN] Would execute: {cmd_str}")
            print(f"[DRY-RUN] Would execute: {cmd_str}")
            return ""
        logger.debug(f"Executing command: {cmd_str}")
        try:
            result = subprocess.run(command, check=True, capture_output=True, text=True)
            logger.debug(f"Command output: {result.stdout}")
            return result.stdout
        except subprocess.CalledProcessError as e:
            logger.error(f"Command failed: {cmd_str}")
            logger.error(f"Output: {e.stdout}")
            logger.error(f"Error: {e.stderr}")
            raise Exception(f"Execution failed for command {cmd_str}: {e.stderr}")

    def render_values_file(self):
        """Render the values file from template."""
        logger.info("Rendering values file from template")
        context = {
            'chart_name': self.chart_name,
            'chart_repo': self.chart_repo,
            'chart_version': self.chart_version,
            'object_storage_class': self.object_storage_class,
            'customer_root_domain': self.customer_root_domain,
            'console_ingress_host': self.console_ingress_host,
            's3_ingress_host': self.s3_ingress_host,
            'cloud_provider': self.cloud_provider,
            'customer': self.customer,
        }
        output_dir = os.path.dirname(self.values_path)
        os.makedirs(output_dir, exist_ok=True)
        try:
            self.render_template(self.render_template_values_path, self.values_path, context)
            logger.info(f"Successfully rendered values file to {self.values_path}")
        except Exception as e:
            logger.error(f"Failed to render values file: {str(e)}")
            raise

    def render_template(self, template_path, output_path, context):
        """Render a Jinja2 template to a file."""
        logger.debug(f"Rendering template {template_path} to {output_path}")
        env = Environment(autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False), loader=FileSystemLoader(os.path.dirname(template_path)))
        template = env.get_template(os.path.basename(template_path))
        output = template.render({**context, 'size': self.size, 'platform_environment': self.platform_environment})
        with open(output_path, 'w') as f:
            f.write(output)
        logger.debug("Template rendered successfully")

    @classmethod
    def from_cli_args(cls, args):
        return cls(
            chart_version=args.chart_version,
            customer=args.customer,
            metadata_collector=args.metadata_collector,
            cloud_provider=args.cloud_provider,
            domain_name=args.domain_name,
            object_storage_class=args.object_storage_class,
            project_id=args.project_id,
            cluster_name=args.cluster_name,
            kube_config_path=args.kube_config_path,
            platform_environment=getattr(args, 'environment', None),
            namespace=args.namespace,
        )

    PLATFORM_BUCKETS = {
        "logs-fast2dev-bucket": ("LogsStorageAgent", "data-platform-monitoring/buckets-secrets"),
    }

    def _ensure_platform_bucket_secrets(self):
        """Create Vault entries for platform buckets added after the first install."""
        if self.dry_run:
            return
        import secrets as pysecrets
        import string
        from utils.customer_secret_manager_operations import CustomerSecretManager
        alphabet = string.ascii_letters + string.digits
        for bucket, (access_key, consumer_path) in self.PLATFORM_BUCKETS.items():
            secret_key = "".join(pysecrets.choice(alphabet) for _ in range(32))
            created = CustomerSecretManager.ensure_vault_secret(
                f"global-object-storage/root-buckets-secrets/{bucket}-admin",
                {"CONSOLE_ACCESS_KEY": access_key, "CONSOLE_SECRET_KEY": secret_key},
                self.kube_config,
            )
            if created:
                CustomerSecretManager.ensure_vault_secret(
                    consumer_path,
                    {"bucket": bucket, "accessKey": access_key, "secretKey": secret_key},
                    self.kube_config,
                )

    def run(self):
        """Main execution method."""
        logger.info(f"Starting Platform Object Storage deployment for customer: {self.customer}")
        try:
            self._check_storage_class_exists()
            self._ensure_platform_bucket_secrets()

            self.render_values_file()

            logger.info("Deploying RustFS object storage")
            self.deploy_service(
                chart_repo_name=self.chart_repo_name,
                chart_repo=self.chart_repo,
                deployment_name=self.deployment_name,
                chart_name=self.chart_name,
                chart_version=self.chart_version,
                namespace=self.namespace,
                values_path=self.values_path,
            )

            logger.info("Waiting for RustFS StatefulSet pods to be ready...")
            wait_for_pods_ready(
                label_selector="app.kubernetes.io/instance=object-storage",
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
                "deploy_date": datetime.now().strftime("%Y-%m-%d"),
            }
            logger.info("Adding deployment record to metadata collector")
            self.metadata_collector.add_deployment_record(deployment_record)
            logger.info("Platform Object Storage deployment completed successfully")
            return "Platform Object Storage deployed successfully"
        except Exception as e:
            logger.error(f"Deployment failed: {str(e)}")
            raise


def main():
    parser = argparse.ArgumentParser(
        description="Platform Object Storage Deployment Tool",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    required_args = parser.add_argument_group('required core arguments')
    required_args.add_argument('--customer', required=True, help='Customer tenant name')
    required_args.add_argument('--chart_version', required=True, help='Chart version for rustfs/rustfs')
    required_args.add_argument(
        '--cloud_provider', required=True,
        choices=['gcp', 'aws', 'azure', 'self-managed'],
        help='Cloud provider where the cluster is running',
    )
    required_args.add_argument('--domain_name', required=True, help='Domain name for the customer')
    required_args.add_argument('--object_storage_class', required=True, help='StorageClass name (must exist on cluster)')

    optional_args = parser.add_argument_group('optional arguments')
    optional_args.add_argument('--project_id', help='Cloud provider project ID (default: fast2dev-{customer})')
    optional_args.add_argument('--cluster_name', help='Kubernetes cluster name (default: fast2dev-{customer}-platform)')
    optional_args.add_argument('--kube_config_path', help='Path to kubeconfig file')
    optional_args.add_argument('--namespace', default='global-object-storage', help='Kubernetes namespace (default: global-object-storage)')
    optional_args.add_argument('--metadata_file', default='deployment_metadata.json')
    optional_args.add_argument('--skip_metadata', action='store_true')
    optional_args.add_argument('--debug', action='store_true')

    parser.add_argument('--environment', choices=ENVIRONMENTS, default=None, help='Platform environment used for sizing (production or development)')
    args = parser.parse_args()

    if args.debug:
        logger.setLevel(logging.DEBUG)

    class SimpleMetadataCollector:
        def __init__(self, metadata_file):
            self.metadata_file = metadata_file
            self.deployment_records = []
            if os.path.exists(metadata_file):
                try:
                    with open(metadata_file, 'r') as f:
                        self.deployment_records = json.load(f)
                except json.JSONDecodeError:
                    self.deployment_records = []

        def add_deployment_record(self, record):
            self.deployment_records.append(record)
            try:
                os.makedirs(os.path.dirname(os.path.abspath(self.metadata_file)), exist_ok=True)
                with open(self.metadata_file, 'w') as f:
                    json.dump(self.deployment_records, f, indent=2)
            except Exception as e:
                logger.error(f"Failed to write metadata: {str(e)}")

    class DummyMetadataCollector:
        def add_deployment_record(self, record):
            pass

    metadata_collector = DummyMetadataCollector() if args.skip_metadata else SimpleMetadataCollector(args.metadata_file)
    args.metadata_collector = metadata_collector

    try:
        operator = PlatformObjectStorage.from_cli_args(args)
        result = operator.run()
        print("Execution Result:")
        print(result)
    except Exception as e:
        logger.error(f"Deployment failed: {str(e)}")
        if args.debug:
            logger.exception("Detailed error information:")
        sys.exit(1)


if __name__ == "__main__":
    log_file = "object_storage_deployment.log"
    file_handler = logging.FileHandler(log_file)
    file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    logger.addHandler(file_handler)
    main()

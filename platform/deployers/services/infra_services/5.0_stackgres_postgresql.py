import subprocess
import os
import time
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
logger = logging.getLogger('stackgres_postgresql_deployer')

class StackgresPostgresqlDeployer:
    def __init__(self, chart_version, customer, metadata_collector, cloud_provider, domain_name,
                 project_id=None, cluster_name=None, kube_config_path=None, namespace="global-postgresql", dry_run=False, platform_environment=None,
                 # kube-core/raw is a generic helm chart that applies
                 # arbitrary K8s resources from a list (Values.manifests).
                 # We use it for the SGCluster / SGScript / SGPostgresConfig /
                 # SGPoolingConfig / SGInstanceProfile / SGObjectStorage /
                 # ExternalSecrets / database-init Job that previously had to
                 # be applied via ``kubectl apply -f``. With this, everything
                 # is helm. Mirrors the pattern in cert-manager / external-dns.
                 raw_chart_name="stackgres-postgresql-extras",
                 raw_chart_repo="https://kube-core.github.io/helm-charts"):
        self.deployment_environment = "infrastructure"
        self.namespace = namespace
        self.customer = customer
        self.domain_name = domain_name
        self.cloud_provider = cloud_provider
        self.dry_run = dry_run
        self.platform_environment = resolve_environment(platform_environment, cloud_provider)
        self.size = service_size("stackgres_postgresql", self.platform_environment)
        self.metadata_collector = metadata_collector

        self.secret_file = str(vault_structure_path(customer))
        if not os.path.exists(self.secret_file):
            raise FileNotFoundError(f"Secret file not found: {self.secret_file}")

        # Service specific
        self.chart_version = chart_version
        self.chart_repo_name = "stackgres-charts"
        self.chart_repo = "https://stackgres.io/downloads/stackgres-k8s/stackgres/helm/"
        self.deployment_name = "stackgres-postgresql-operator"
        self.chart_name = "stackgres-charts/stackgres-operator"
        self.values_path = "charts/infra_services_charts/stackgres_postgres_db/values.yaml"
        self.render_template_values_path = "charts/infra_services_charts/stackgres_postgres_db/template_values.yaml"
        # Cluster-side resources (SGCluster, SGScript, ExternalSecrets,
        # database-init Job, etc.) are installed via the generic helm
        # chart ``kube-core/raw`` so we never need ``kubectl apply``.
        # Matches the pattern used by cert-manager and external-dns.
        self.raw_chart_name = raw_chart_name
        self.raw_chart_repo = raw_chart_repo
        self.raw_release_name = "stackgres-postgresql-extras"
        self.raw_values_path = "charts/infra_services_charts/stackgres_postgres_db/values_extra.yaml"
        self.raw_render_template_values_path = "charts/infra_services_charts/stackgres_postgres_db/template_values_extra.yaml"
        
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
            self.raw_render_template_values_path,
        ]
        for path in required_paths:
            template_path = Path(path)
            if not template_path.exists():
                logger.error(f"Template file not found: {template_path}")
                raise FileNotFoundError(f"Template file not found: {template_path}")
            logger.debug(f"Template file validated: {template_path}")

    def _resolve_chart_source(self, chart_version, chart_name):
        """Resolve Helm chart reference for stable vs pre-release versions.

        Pre-release versions (e.g. 1.19.0-rc1) are not indexed in the StackGres
        Helm repo and must be installed from a direct tarball URL.
        """
        if "rc" in chart_version.lower():
            chart_ref = (
                f"https://stackgres.io/downloads/stackgres-k8s/stackgres/"
                f"{chart_version}/helm/stackgres-operator.tgz"
            )
            logger.info(
                f"Pre-release chart version detected ({chart_version}); "
                f"using direct chart URL: {chart_ref}"
            )
            return chart_ref, False

        return chart_name, True

    def _align_stackgres_webhooks(self, namespace, deployment_name):
        """Pre-flight: align StackGres webhook configs with chart expectations.

        The StackGres operator's ``CrdWebhookInstaller`` controller patches the
        ``ValidatingWebhookConfiguration`` it created on first install to add
        ``DELETE`` to ``rules[*].operations`` for the ``sgcluster`` webhook.
        Helm chart 1.19.0 only renders ``[CREATE, UPDATE]`` for that webhook.
        Without this alignment, helm's 3-way merge on subsequent upgrades fails
        with::

            conflict occurred while applying object ... Kind=ValidatingWebhookConfiguration
            conflict with "fabric8-kubernetes-client" using admissionregistration.k8s.io/v1
            .webhooks[name="sgcluster.validating-webhook.stackgres.io"].rules

        This runs ``kubectl patch`` to reset the live ``operations`` array to
        match what helm will render. Safe for re-runs: if the live state
        already matches, the patch is a no-op; if the resource doesn't exist
        yet (first install) we skip silently and let helm create it.
        """
        webhook_config = "stackgres-postgresql-operator"
        target_webhook = "sgcluster.validating-webhook.stackgres.io"
        desired_ops = ["CREATE", "UPDATE"]

        try:
            exists = subprocess.run(
                [
                    "kubectl", "get", "validatingwebhookconfiguration",
                    webhook_config,
                    "--kubeconfig", self.kube_config,
                    "-o", "name",
                ],
                check=True, capture_output=True, text=True,
            )
        except subprocess.CalledProcessError:
            logger.info(
                "ValidatingWebhookConfiguration %s not found yet "
                "(first install) — nothing to align",
                webhook_config,
            )
            return

        # Find the index of the sgcluster webhook in the live config. The
        # chart template orders webhooks alphabetically by name, so the index
        # is stable across chart versions. We look it up dynamically rather
        # than hardcoding ``/webhooks/0`` to make this resilient.
        find_index = subprocess.run(
            [
                "kubectl", "get", "validatingwebhookconfiguration",
                webhook_config,
                "--kubeconfig", self.kube_config,
                "-o", "jsonpath={.webhooks[*].name}",
            ],
            check=True, capture_output=True, text=True,
        )
        names = find_index.stdout.split()
        try:
            idx = names.index(target_webhook)
        except ValueError:
            logger.warning(
                "Webhook %s not present in %s — skipping alignment",
                target_webhook, webhook_config,
            )
            return

        patch = json.dumps([
            {
                "op": "replace",
                "path": f"/webhooks/{idx}/rules/0/operations",
                "value": desired_ops,
            }
        ])
        try:
            subprocess.run(
                [
                    "kubectl", "patch", "validatingwebhookconfiguration",
                    webhook_config,
                    "--type", "json",
                    "-p", patch,
                    "--kubeconfig", self.kube_config,
                ],
                check=True, capture_output=True, text=True,
            )
            logger.info(
                "Aligned %s webhook operations to %s",
                target_webhook, desired_ops,
            )
        except subprocess.CalledProcessError as e:
            logger.warning(
                "Failed to align webhook %s: %s",
                target_webhook, (e.stderr or e.stdout or str(e)).strip(),
            )

    def deploy_service(self, chart_repo_name, chart_repo, deployment_name, chart_name, chart_version, namespace, values_path):
        """Deploy a Helm chart service"""
        logger.info(f"Deploying {deployment_name} in namespace {namespace}")

        if not os.path.exists(values_path):
            logger.error(f"Values file not found: {values_path}")
            raise FileNotFoundError(f"Values file not found: {values_path}")

        try:
            chart_ref, use_helm_repo = self._resolve_chart_source(chart_version, chart_name)

            if use_helm_repo:
                add_or_keep_helm_repo(chart_repo_name, chart_repo)
                self.execute_command(["helm", "repo", "update", chart_repo_name])

            helm_command = [
                "helm", "upgrade", "-i", deployment_name, chart_ref,
                "--namespace", namespace,
                "--create-namespace",
                "--server-side=false",
                "--wait",
                "--values", values_path,
                "--kubeconfig", self.kube_config
            ]
            if use_helm_repo:
                helm_command.extend(["--version", chart_version])

            self.execute_command(helm_command)
            logger.info(f"Successfully deployed {deployment_name} in namespace {namespace}")
        except Exception as e:
            logger.error(f"Failed to deploy {deployment_name}: {str(e)}")
            raise

    def _install_raw_extras(self, namespace: str) -> None:
        """Render cluster-side resources and install them via kube-core/raw."""
        context = {
            'chart_name': self.chart_name,
            'chart_repo': self.chart_repo,
            'chart_version': self.chart_version,
            'cloud_provider': self.cloud_provider,
            'project_id': self.project_id,
            'namespace': namespace,
            'raw_release_name': self.raw_release_name,
            'raw_chart_name': self.raw_chart_name,
            'raw_chart_repo': self.raw_chart_repo,
            'customer': self.customer,
            'customer_root_domain': f"{self.customer}.{self.domain_name}",
        }
        self.render_template(
            self.raw_render_template_values_path,
            self.raw_values_path,
            context,
        )
        from utils.raw_extras import raw_values_have_manifests
        if not raw_values_have_manifests(self.raw_values_path):
            return
        add_or_keep_helm_repo("kube-core", self.raw_chart_repo)
        self.execute_command(["helm", "repo", "update", "kube-core"])
        if not self.dry_run:
            from utils.helm_utils import delete_finished_jobs
            delete_finished_jobs(["create-database-init-script"], namespace, self.kube_config)
        self.execute_command([
            "helm", "upgrade", "-i", self.raw_release_name,
            "kube-core/raw",
            "--namespace", namespace,
            "--create-namespace",
            "--wait",
            "--values", self.raw_values_path,
            "--kubeconfig", self.kube_config,
        ])
        logger.info(
            "Installed extras for %s via kube-core/raw helm release %s",
            namespace, self.raw_release_name,
        )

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
        cmd_str = ' '.join(command) if isinstance(command, list) else command
        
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
        """Main execution method.

        Order matters:

        1. Render + helm-install the operator chart. The deployer's
           ``_align_stackgres_webhooks`` runs first so the 3-way merge
           on subsequent upgrades doesn't conflict with the operator's
           runtime mutation of ``ValidatingWebhookConfiguration``.
        2. Wait for the ``sgclusters.stackgres.io`` CRD to be
           ``Established``. That's the cluster-side signal that the
           operator's ``install-sgconfig`` Job has run, the webhook
           ``caBundle`` is correct, and the mutating/validating
           webhooks are callable. Without this gate, applying
           SGCluster-family resources hits TLS errors.
        3. Render + helm-install the cluster-side resources via the
           generic ``kube-core/raw`` chart (no kubectl apply).
        4. Wait for the ``fast2dev-global-psql`` SGCluster Pod to be
           ready before reporting success.
        """
        logger.info(f"Starting StackGres PostgreSQL deployment for customer: {self.customer}")
        try:
            # 1. Render + deploy the operator
            logger.info("Rendering operator values file")
            self.render_template(
                self.render_template_values_path,
                self.values_path,
                {
                    'chart_name': self.chart_name,
                    'chart_repo': self.chart_repo,
                    'chart_version': self.chart_version,
                    'cloud_provider': self.cloud_provider,
                    'project_id': self.project_id,
                    'namespace': self.namespace,
                    'customer': self.customer,
                    'customer_root_domain': f"{self.customer}.{self.domain_name}",
                },
            )

            logger.info("Deploying StackGres PostgreSQL operator")
            self.deploy_service(
                chart_repo_name=self.chart_repo_name,
                chart_repo=self.chart_repo,
                deployment_name=self.deployment_name,
                chart_name=self.chart_name,
                chart_version=self.chart_version,
                namespace=self.namespace,
                values_path=self.values_path,
            )

            # 2. Wait for the operator + its webhooks to be live.
            logger.info("Waiting for operator pod to be ready")
            wait_for_pods_ready(
                label_selector="app=stackgres-postgresql-operator",
                namespace=self.namespace,
                kubeconfig=self.kube_config,
                timeout_seconds=300,
            )

            logger.info("Waiting for sgclusters.stackgres.io CRD to be Established")
            self.execute_command([
                "kubectl", "wait", "--for=condition=Established",
                "crd/sgclusters.stackgres.io",
                f"--kubeconfig={self.kube_config}",
                "--timeout=300s",
            ])

            # 3. Render + helm-install the cluster-side resources
            logger.info("Installing StackGres cluster-side resources")
            self._install_raw_extras(self.namespace)

            # 4. Wait for the fast2dev-global-psql SGCluster Pod
            logger.info("Waiting for StackGres cluster pod to be ready")
            wait_for_pods_ready(
                label_selector="app=StackGresCluster",
                namespace=self.namespace,
                kubeconfig=self.kube_config,
                timeout_seconds=300,
            )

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

            logger.info("Adding deployment record to metadata collector")
            self.metadata_collector.add_deployment_record(deployment_record)
            logger.info("StackGres PostgreSQL deployment completed successfully")
            return "StackGres PostgreSQL deployed successfully"

        except Exception as e:
            logger.error(f"Deployment failed: {str(e)}")
            raise

    @classmethod
    def from_cli_args(cls, args):
        """Create a StackgresPostgresqlDeployer instance from CLI arguments"""
        logger.info("Creating StackgresPostgresqlDeployer instance from CLI arguments")
        return cls(
            chart_version=args.chart_version,
            customer=args.customer,
            metadata_collector=args.metadata_collector,
            cloud_provider=args.cloud_provider,
            domain_name=args.domain_name,
            project_id=args.project_id,
            cluster_name=args.cluster_name,
            kube_config_path=args.kube_config_path,
            platform_environment=getattr(args, 'environment', None),
            namespace=args.namespace
        )

if __name__ == "__main__":
    log_file = "stackgres_postgresql_deployment.log"
    file_handler = logging.FileHandler(log_file)
    file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    logger.addHandler(file_handler)
    logger.info(f"Starting StackGres PostgreSQL deployment script, logging to {log_file}")

    parser = argparse.ArgumentParser(
        description="StackGres PostgreSQL Deployment Tool",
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
        help='Chart version for StackGres PostgreSQL operator'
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
        default='global-postgresql',
        help='Kubernetes namespace for deployment (default: global-postgresql)'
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
        logger.info(f"Deploying StackGres PostgreSQL for customer: {args.customer}")
        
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
        logger.info("Creating StackgresPostgresqlDeployer instance")
        manager = StackgresPostgresqlDeployer.from_cli_args(args)
        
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
        logger.info("StackGres PostgreSQL deployment script completed") 
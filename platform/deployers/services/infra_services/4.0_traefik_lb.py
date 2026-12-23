import subprocess
import os
from datetime import datetime
import json
import sys
import argparse
import logging
from pathlib import Path
from jinja2 import Environment, FileSystemLoader, TemplateNotFound, select_autoescape # type: ignore
from utils.helm_utils import add_or_keep_helm_repo
from utils.readiness import loadbalancer_ip
from utils.environment_profiles import ENVIRONMENTS, resolve_environment, service_size

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger('traefik_ingress_deployer')

class TraefikIngress:
    def __init__(self, chart_version, customer, whitelisted_environment_ips, metadata_collector,
                 cloud_provider, domain_name, project_id=None, cluster_name=None, region=None,
                 kube_config_path=None, external_ip=None, namespace="traefik-ingress", dry_run=False, platform_environment=None,
                 # Drives the chart's self-signed ClusterIssuer + wildcard
                 # Certificate block. The CLI passes this from
                 # ``state.config['secrets_cert_provider']`` (collected by
                 # the wizard). Default of ``selfsigned`` is the safe
                 # back-compat fallback for callers that don't pass it.
                 cert_provider=None, state=None, cert_email=None):
        self.deployment_environment = "infrastructure"
        self.namespace = namespace
        self.customer = customer
        self.domain_name = domain_name
        self.cloud_provider = cloud_provider
        self.whitelisted_environment_ips = [whitelisted_environment_ips] if isinstance(whitelisted_environment_ips, str) else whitelisted_environment_ips
        self.metadata_collector = metadata_collector
        self.dry_run = dry_run
        self.platform_environment = resolve_environment(platform_environment, cloud_provider)
        self.size = service_size("traefik_lb", self.platform_environment)
        # Optional state attachment — used by the render context to pull
        # ``secrets_cert_email`` / ``user_email`` for the Let's Encrypt
        # ClusterIssuer's ``spec.acme.email`` field. CLI passes the full
        # state; dev_test_*/direct callers may omit it (the email will
        # then fall back to ``user_email`` from the same context, or to
        # the explicit ``cert_email`` kwarg).
        self.state = state
        # Explicit email override (used when state isn't wired up, e.g.
        # dev_test_*). The CLI path passes state and ignores this kwarg.
        self.cert_email = cert_email
        # See kwarg docstring; fallback only kicks in when the deployer
        # is invoked directly (e.g. dev_test_*) without going through the
        # CLI. The CLI passes the wizard-collected value explicitly.
        self.cert_provider = cert_provider or "selfsigned"
        if not cert_provider:
            logger.warning(
                "TraefikLB: no cert_provider supplied; defaulting to "
                "'selfsigned'. Pass --cert-provider <slug> (CLI) to "
                "override."
            )
        
        # Cloud Provider Specific
        try:
            if self.cloud_provider == "gcp":
                if project_id and project_id.strip():
                    self.project_id = project_id
                    logger.info(f"Using provided project_id: {self.project_id}")
                else:
                    self.project_id = f"fast2dev-{customer}"
                    logger.warning(f"No project_id provided, using default: {self.project_id}")
                self.region = region if region else "europe-central2"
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

        # Service specific
        self.chart_version = chart_version
        self.external_ip = external_ip
        self.customer_main_domain = f"{self.customer}.{self.domain_name}"
        self.deployment_name = "traefik-ingress"
        self.chart_repo_name = "traefik"
        self.chart_name = "traefik/traefik"
        self.chart_repo = "https://helm.traefik.io/traefik"
        self.values_path = "charts/infra_services_charts/traefik_lb/values.yaml"
        self.render_template_values_path = "charts/infra_services_charts/traefik_lb/template_values.yaml"
        
        # MetadataCollection
        self.app_name = self.chart_name.split('/')[1]
        
        # Validate template paths
        self._validate_template_paths()

    def _validate_template_paths(self):
        """Validate that all required template files exist"""
        template_path = Path(self.render_template_values_path)
        if not template_path.exists():
            logger.error(f"Template file not found: {template_path}")
            raise FileNotFoundError(f"Template file not found: {template_path}")
        logger.debug(f"Template file validated: {template_path}")

    def _ensure_traefik_crds(self):
        """Apply the traefik.io CRDs of the deployed chart version.

        Helm installs a chart's ``crds/`` only on first install and never
        upgrades them, so every run applies the CRDs that ship with
        ``self.chart_version``.
        """
        import glob
        import shutil
        pull_dir = f"/tmp/traefik-chart-pull-{self.chart_version}"
        pattern = f"{pull_dir}/traefik/crds/traefik.io_*.yaml"
        crd_files = sorted(glob.glob(pattern))
        if not crd_files:
            shutil.rmtree(pull_dir, ignore_errors=True)
            self.execute_command([
                "helm", "pull", "traefik/traefik",
                "--version", self.chart_version,
                "--untar", "--untardir", pull_dir,
            ])
            crd_files = sorted(glob.glob(pattern))
        if not crd_files:
            logger.warning("traefik CRDs not found locally — traefik pod will log 'Failed to watch' errors")
            return
        for f in crd_files:
            self.execute_command([
                "kubectl", "apply", "--server-side", "--force-conflicts", "-f", f,
                "--kubeconfig", self.kube_config,
            ])
            logger.info("Applied traefik CRD: %s", os.path.basename(f))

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

            # Install traefik CRDs (chart ships them in crds/ but the
            # helm manifest doesn't include them).
            self._ensure_traefik_crds()

            # Formulate the Helm upgrade command properly as a list.
            # NOTE: no --wait. helm's --wait blocks on every resource's
            # ``Ready`` condition, including the cert-manager
            # Certificate — but DNS-01 issuance can take minutes (or
            # fail/retry indefinitely). Cert readiness is verified
            # separately via ``kubectl get certificate`` after the
            # deployer returns.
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

    def reserved_address_name(self):
        """Name of the reserved GCP address that holds ``external_ip``.

        ``04-external-ip-traefik`` reserves the address and writes its IP to
        ``external_ip_traefik.txt``; the installer passes that IP here. GKE binds a
        reserved address only through its name, so look the name up by the IP.
        """
        if not self.external_ip:
            raise ValueError(
                "Traefik on GCP needs the reserved IP. Phase 1 writes it to "
                "terraform/google_cloud/terragrunt/bi-platform/04-external-ip-traefik/external_ip_traefik.txt "
                "and the installer keeps it as infra_external_ip in the deployment state. "
                "Restore the deployment files with --from-repo, or apply 04-external-ip-traefik, and run again."
            )
        if self.dry_run:
            return f"{self.project_id}-traefik-ext-ip"
        result = subprocess.run(
            ["gcloud", "compute", "addresses", "list", f"--project={self.project_id}",
             f"--filter=address={self.external_ip}", "--format=value(name)"],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            raise RuntimeError(f"Cannot list reserved addresses in {self.project_id}: {result.stderr.strip()}")
        names = result.stdout.split()
        if len(names) != 1:
            raise ValueError(f"{self.external_ip} is not a reserved address in project {self.project_id}")
        return names[0]

    def warn_if_address_moves(self):
        """Log when the running load balancer is not on the reserved IP: this deploy moves it."""
        if self.dry_run or not self.external_ip:
            return
        current = loadbalancer_ip(self.namespace, self.kube_config)
        if current and current != self.external_ip:
            logger.warning(
                f"Traefik load balancer moves from {current} to the reserved IP {self.external_ip}. "
                f"Every DNS record that points to {current} must point to {self.external_ip}."
            )

    def render_values_file(self):
        """Render the values file from template"""
        logger.info("Rendering values file from template")
        try:
            context = {
                'chart_name': self.chart_name,
                'chart_repo': self.chart_repo,
                'chart_version': self.chart_version,
                'project_id': self.project_id,
                'loadBalancerSourceRanges': self.whitelisted_environment_ips,
                'loadBalancerIP': self.external_ip,
                'loadBalancerIPName': self.reserved_address_name() if self.cloud_provider == "gcp" else None,
                'customer': self.customer,
                "cloud_provider": self.cloud_provider,
                'customer_main_domain': self.customer_main_domain,
                # Drives the chart's self-signed ClusterIssuer +
                # wildcard Certificate block (see
                # template_values.yaml around line 1026). Previously
                # the chart used ``cloud_provider == "self-managed"``
                # as a proxy, which forced self-signed behavior even
                # when the user picked a real cert provider in the
                # wizard. Now decoupled.
                'cert_provider': self.cert_provider,
                # DNS provider slug (e.g. "coredns", "pdns", "cloudflare").
                # Lets the template branch on the legacy self-managed +
                # CoreDNS path (where self-signed certs + relaxed K8s
                # provider flags are used) vs the modern self-managed +
                # PowerDNS path (where LE + cert-manager webhook handles
                # real certs and traefik keeps tight defaults).
                'dns_provider': (
                    self.state.config.get('secrets_dns_provider')
                    if self.state is not None
                    else None
                ),
                # ACME account email for the Let's Encrypt ClusterIssuer.
                # Pulled from state.config['secrets_cert_email']
                # (collected by the wizard) with user_email as the
                # secondary fallback. Previously missing → Let's Encrypt
                # rejected the empty email at ACME registration.
                'secrets_cert_email': (
                    self.state.config.get('secrets_cert_email')
                    if self.state is not None
                    else None
                ) or self.cert_email,
                'user_email': (
                    self.state.config.get('user_email')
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
            source = Path(template_path).read_text()
            source = self._escape_helm_template_syntax(source)
            env = Environment(autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False), loader=FileSystemLoader(os.path.dirname(template_path)))
            template = env.from_string(source)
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

    @staticmethod
    def _escape_helm_template_syntax(source: str) -> str:
        """Escape helm template syntax so Jinja2 does not parse it.

        The stock traefik chart ``template_values.yaml`` contains helm
        expressions like ``{{ template \"traefik.fullname\" . }}`` and
        ``{{ .Chart.Name }}`` in values. Jinja2 treats ``{{ }}`` as a
        variable block and bails on the leading ``.`` or ``template``
        keyword. This pre-processor wraps helm-style expressions in
        ``{% raw %}...{% endraw %}`` so Jinja2 leaves them untouched
        *outside* of any existing ``{% raw %}...{% endraw %}`` regions
        (nested raw is a Jinja2 syntax error). Plain Jinja2
        expressions (variables like ``{{ chart_name }}``) are evaluated
        normally. The user's template file is not modified — only the
        in-memory string we pass to Jinja2.
        """
        import re
        helm_pattern = re.compile(
            r"\{\{[^}]*(?:\.([A-Z][A-Za-z0-9.]*)|(?:template|include)\s+\\*\"[^\"]*\\*\"\s+\.)[^}]*\}\}"
        )
        raw_pattern = re.compile(
            r"\{%-?\s*raw\s*-?%\}|\{%-?\s*endraw\s*-?%\}"
        )

        pieces = []
        last = 0
        in_raw = False
        for m in raw_pattern.finditer(source):
            segment = source[last:m.start()]
            if not in_raw:
                segment = helm_pattern.sub(
                    lambda x: "{% raw %}" + x.group(0) + "{% endraw %}",
                    segment,
                )
            pieces.append(segment)
            pieces.append(m.group(0))
            last = m.end()
            in_raw = not in_raw
        tail = source[last:]
        if not in_raw:
            tail = helm_pattern.sub(
                lambda x: "{% raw %}" + x.group(0) + "{% endraw %}", tail
            )
        pieces.append(tail)
        return "".join(pieces)

    def run(self):
        """Main execution method"""
        logger.info(f"Starting Traefik Ingress deployment for customer: {self.customer}")
        try:
            # Deployment
            self.warn_if_address_moves()
            self.render_values_file()
            
            # Deploy the main service
            self.deploy_service(
                chart_repo_name=self.chart_repo_name,
                chart_repo=self.chart_repo,
                deployment_name=self.deployment_name,
                chart_name=self.chart_name,
                chart_version=self.chart_version,
                namespace=self.namespace,
                values_path=self.values_path
            )
            
            # Metadata Collection
            app_version = self.get_deployed_app_version(self.deployment_name, self.namespace)
            deployment_record = {
                "customer": self.customer,
                "customer_main_domain": self.customer_main_domain,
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
            logger.info("Traefik Ingress deployment completed successfully")
            return "Traefik Ingress deployed successfully"
        except Exception as e:
            logger.error(f"Deployment failed: {str(e)}")
            raise

    @classmethod
    def from_cli_args(cls, args):
        """Create a TraefikIngress instance from CLI arguments"""
        logger.info("Creating TraefikIngress instance from CLI arguments")
        return cls(
            chart_version=args.chart_version,
            customer=args.customer,
            whitelisted_environment_ips=args.whitelisted_environment_ips,
            metadata_collector=args.metadata_collector,
            cloud_provider=args.cloud_provider,
            project_id=args.project_id,
            cluster_name=args.cluster_name,
            domain_name=args.domain_name,
            region=args.region,
            kube_config_path=args.kube_config_path,
            platform_environment=getattr(args, 'environment', None),
            external_ip=args.external_ip,
            namespace=args.namespace
        )

if __name__ == "__main__":
    # Configure file logging if running as main script
    log_file = "traefik_ingress_deployment.log"
    file_handler = logging.FileHandler(log_file)
    file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    logger.addHandler(file_handler)
    logger.info(f"Starting Traefik Ingress deployment script, logging to {log_file}")
    
    parser = argparse.ArgumentParser(
        description="Traefik Ingress Deployment Tool",
        formatter_class=argparse.RawDescriptionHelpFormatter
    )

    # Required arguments
    required_args = parser.add_argument_group('required arguments')
    required_args.add_argument(
        '--customer',
        required=True,
        help='Customer tenant name (lowercase letters, numbers, and hyphens only)'
    )
    required_args.add_argument(
        '--domain_name',
        required=True,
        help='Domain name for the customer'
    )
    required_args.add_argument(
        '--chart_version',
        required=True,
        help='Chart version for traefik'
    )
    required_args.add_argument(
        '--whitelisted_environment_ips',
        required=True,
        nargs='+',
        help='Whitelisted IPs for the load balancer (space-separated list)'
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
        '--region',
        help='Cloud provider region (default: europe-central2 for GCP)'
    )
    optional_args.add_argument(
        '--kube_config_path',
        help='Path to kubeconfig file (default: /tmp/{cluster_name}-kubeconfig.yaml)'
    )
    optional_args.add_argument(
        '--external_ip',
        help='External IP address for the load balancer'
    )
    optional_args.add_argument(
        '--namespace',
        default='traefik-ingress',
        help='Kubernetes namespace for deployment (default: traefik-ingress)'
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
        logger.info(f"Deploying Traefik Ingress for customer: {args.customer}")
        logger.info(f"Cloud provider: {args.cloud_provider}")
        logger.info(f"Whitelisted IPs: {args.whitelisted_environment_ips}")
        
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
        logger.info("Creating TraefikIngress manager instance")
        manager = TraefikIngress.from_cli_args(args)
        
        # Run the deployment
        logger.info("Starting deployment process")
        result = manager.run()
        
        logger.info("Execution Result: " + result)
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
        logger.info("Traefik Ingress deployment script completed")
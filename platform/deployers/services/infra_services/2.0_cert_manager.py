import subprocess
import os
from datetime import datetime
import json
import sys
import argparse
import logging
from pathlib import Path
from jinja2 import Environment, FileSystemLoader, TemplateNotFound, select_autoescape # type: ignore
from cli.state import vault_structure_path
from utils.helm_utils import add_or_keep_helm_repo, wait_for_pods_ready
from utils.environment_profiles import ENVIRONMENTS, resolve_environment, service_size

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger('cert_manager_deployer')

class CertManager:
    def __init__(self, chart_version, customer, metadata_collector, user_email, cloud_provider, domain_name,
                 project_id=None, aws_region=None, cluster_name=None, kube_config_path=None, namespace="cert-manager", dry_run=False, platform_environment=None,
                 cert_provider=None, cert_email=None, cert_staging=False,
                 pdns_webhook_chart_version="1.0.0",
                 raw_chart_name="cert-manager-extras",
                 raw_chart_repo="https://kube-core.github.io/helm-charts",
                 state=None):
        self.deployment_environment = "infrastructure"
        self.namespace = namespace
        self.customer = customer
        self.domain_name = domain_name
        self.cloud_provider = cloud_provider
        self.user_email = user_email
        self.metadata_collector = metadata_collector
        self.dry_run = dry_run
        self.platform_environment = resolve_environment(platform_environment, cloud_provider)
        self.size = service_size("cert_manager", self.platform_environment)
        self.state = state
        # Cert-manager issuer config (non-secret knobs) — read by the
        # chart's template_values.yaml via these fields. Actual creds
        # live in ``state.config['secrets_cert_*']`` and are read by
        # the template directly (no in-deployer copies).
        #
        # Prefer the explicit ``cert_provider`` kwarg (CLI flag); fall
        # back to ``state.config['secrets_cert_provider']`` collected
        # by the wizard. We no longer default to ``"selfsigned"`` —
        # silently picking self-signed when the user actually chose a
        # real cert provider in the wizard is the bug we're fixing.
        if cert_provider:
            self.cert_provider = cert_provider
        elif state is not None and state.config.get("secrets_cert_provider"):
            self.cert_provider = state.config["secrets_cert_provider"]
        else:
            raise ValueError(
                "CertManager: no cert_provider supplied. Pass --cert-provider "
                "<slug> or run the wizard (which collects "
                "secrets_cert_provider) before deploying."
            )
        answers = state.config if state is not None else {}
        self.cert_email = cert_email or answers.get("secrets_cert_email") or user_email
        self.cert_staging = bool(cert_staging) or str(answers.get("secrets_cert_staging", "")).lower() == "true"
        
        self.secret_file = str(vault_structure_path(customer))
        if not os.path.exists(self.secret_file):
            raise FileNotFoundError(f"Secret file not found: {self.secret_file}")
        
        # Service specific
        self.chart_version = chart_version
        self.deployment_name = "cert-manager"
        self.chart_repo_name = "jetstack"
        self.chart_name = "jetstack/cert-manager"
        self.chart_repo = "https://charts.jetstack.io"
        self.values_path = "charts/infra_services_charts/cert_manager/values.yaml"
        self.render_template_values_path = "charts/infra_services_charts/cert_manager/template_values.yaml"
        # Extras (ClusterIssuer, Certificate, ExternalSecret) are
        # installed via the generic helm chart kube-core/raw. We render
        # a values file containing `manifests:` (a list of K8s resources)
        # and install the chart with `helm upgrade -i --create-namespace`.
        self.raw_chart_name = raw_chart_name
        self.raw_chart_repo = raw_chart_repo
        self.raw_release_name = "cert-manager-extras"
        self.raw_values_path = "charts/infra_services_charts/cert_manager/values_extra.yaml"
        self.raw_render_template_values_path = "charts/infra_services_charts/cert_manager/template_values_extra.yaml"
        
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
                self.service_account_name = f"cert-manager-k8s-sa@{self.project_id}.iam.gserviceaccount.com"
                self.aws_region = None
                logger.info(f"Configured for GCP with project ID: {self.project_id}")
            elif self.cloud_provider == "aws":  # Leave for future clouds. Not supported yet
                self.service_account_name = None
                self.project_id = None
                self.aws_region = aws_region
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                logger.info(f"Configured for AWS with cluster: {self.cluster_name}")
            elif self.cloud_provider == "azure":  # Leave for future clouds. Not supported yet
                self.service_account_name = None
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                self.aws_region = None
                logger.info(f"Configured for Azure with cluster: {self.cluster_name}")
            elif self.cloud_provider == "self-managed":
                self.aws_region = None
                self.service_account_name = None
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                self.csi_driver_deployment_name = "cert-manager-csi-driver"
                self.csi_driver_chart_name = "jetstack/cert-manager-csi-driver"
                self.csi_driver_values_path = "charts/infra_services_charts/cert_manager/csi_driver_values.yaml"
                self.csi_driver_chart_version = "v0.10.2"
                self.pdns_webhook_deployment_name = "cert-manager-webhook-pdns"
                self.pdns_webhook_chart_name = "zachomedia/cert-manager-webhook-pdns"
                self.pdns_webhook_chart_repo_name = "zachomedia"
                self.pdns_webhook_chart_repo = "https://zachomedia.github.io/cert-manager-webhook-pdns"
                self.pdns_webhook_render_template_values_path = "charts/infra_services_charts/cert_manager/template_pdns_webhook_values.yaml"
                self.pdns_webhook_values_path = "charts/infra_services_charts/cert_manager/pdns_webhook_values.yaml"
                self.pdns_webhook_chart_version = pdns_webhook_chart_version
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
        # pdns webhook is only configured for self-managed clusters.
        pdns_tpl = getattr(self, "pdns_webhook_render_template_values_path", None)
        if pdns_tpl:
            required_paths.append(pdns_tpl)
        for path in required_paths:
            template_path = Path(path)
            if not template_path.exists():
                logger.error(f"Template file not found: {template_path}")
                raise FileNotFoundError(f"Template file not found: {template_path}")
            logger.debug(f"Template file validated: {template_path}")

    def deploy_service(self, chart_repo_name, chart_repo, deployment_name, chart_name, chart_version, namespace, values_path):
        """Install CRDs, helm chart, wait for CRDs, then kube-core/raw extras."""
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
                "--values", values_path,
                "--kubeconfig", self.kube_config
            ]
            self.execute_command(helm_command)
            logger.info(f"Successfully deployed {deployment_name} in namespace {namespace}")

            self._wait_for_cert_manager_crds()
            self._install_raw_extras(namespace=namespace)
        except Exception as e:
            logger.error(f"Failed to deploy {deployment_name}: {str(e)}")
            raise

    # ------------------------------------------------------------------
    # Phase 2 inline: publish cert secrets to Vault
    # ------------------------------------------------------------------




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

    # ------------------------------------------------------------------
    # Vault publishing (Phase 2 inline)
    # ------------------------------------------------------------------

    def _publish_cert_secrets_to_vault(self) -> None:
        """Push cert-manager secrets into Vault so the ExternalSecret
        rendered by ``_install_raw_extras`` can read them.

        Source of truth: ``state.config['secrets_cert_*']`` (collected
        by the wizard in Phase 4). Only keys required by the chosen
        cert provider are pushed — the catalog at
        ``cli.cert_providers.ALL_PROVIDERS`` maps provider slug →
        required inputs.
        """
        if not self.state:
            logger.warning(
                "CertManager: no state attached, skipping Vault publish."
            )
            return

        # Lazy import — avoid pulling CustomerSecretManager at module
        # load time (heavy dependency chain).
        from utils.customer_secret_manager_operations import (
            CustomerSecretManager,
        )

        # Find the chosen provider in the catalog.
        # Use the deployer's already-resolved cert_provider (set in
        # __init__ with explicit error if missing). Falling back to
        # ``"selfsigned"`` here would re-introduce the bug we just
        # removed at __init__.
        provider_slug = self.cert_provider
        try:
            from cli.cert_providers import ALL_PROVIDERS
            provider = next(
                p for p in ALL_PROVIDERS if p.slug == provider_slug
            )
        except (ImportError, StopIteration):
            logger.warning(
                f"CertManager: provider '{provider_slug}' not found in "
                f"catalog, skipping Vault publish."
            )
            return

        # Collect every secret_cert_* key required by the provider.
        secrets_to_publish: dict[str, str] = {}
        for inp in provider.required_inputs:
            value = self.state.config.get(f"secrets_cert_{inp.key}")
            if value:
                secrets_to_publish[inp.key] = str(value)

        if not secrets_to_publish:
            logger.info(
                "CertManager: no cert secrets to publish (self-signed "
                "or empty provider config)."
            )
            return

        # publish_extra_secrets is a staticmethod — no need to
        # instantiate CustomerSecretManager (which would run a heavy
        # init chain that needs repo URLs, git tokens, etc.).
        ok = CustomerSecretManager.publish_extra_secrets(
            service_name="cert-manager",
            secrets=secrets_to_publish,
            kube_config_path=self.kube_config,
            customer=self.customer,
        )
        if not ok:
            raise RuntimeError(
                "CertManager: failed to publish cert secrets to Vault"
            )
        logger.info(
            f"CertManager: published {len(secrets_to_publish)} keys to "
            f"Vault under cert-manager/"
        )

    def _wait_for_cert_manager_crds(self) -> None:
        """Block until CRDs are Established AND the webhook is Ready."""
        if self.dry_run:
            return

        crds = [
            "clusterissuers.cert-manager.io",
            "certificaterequests.cert-manager.io",
        ]
        for crd in crds:
            cmd = [
                "kubectl", "wait", "--for=condition=Established",
                f"crd/{crd}",
                f"--kubeconfig={self.kube_config}",
                "--timeout=120s",
            ]
            try:
                self.execute_command(cmd)
                logger.info(f"CRD ready: {crd}")
            except Exception as exc:
                logger.warning(f"CRD wait failed for {crd}: {exc}")

        # Webhook must be Ready before we submit ClusterIssuer/Certificate
        # — the apiserver validates those via the webhook service and
        # the TLS handshake fails if the webhook serving cert is not yet
        # written by the controller.
        try:
            wait_for_pods_ready(
                label_selector="app.kubernetes.io/instance=cert-manager,app.kubernetes.io/component=webhook",
                namespace="cert-manager",
                kubeconfig=self.kube_config,
                timeout_seconds=180,
            )
            logger.info("cert-manager webhook Ready")
        except Exception as exc:
            logger.warning(f"cert-manager webhook wait failed: {exc}")

    def _install_raw_extras(self, namespace: str) -> None:
        """Render the extras (ClusterIssuer + Certificate +
        ExternalSecret) as a list of K8s resources and install them
        via the generic ``kube-core/raw`` helm chart.

        The chart's template iterates over ``Values.manifests`` and
        applies each one as a K8s resource — same effect as the
        previous ``kubectl apply -f values_extra.yaml``, but entirely
        via ``helm upgrade -i --create-namespace``. No kubectl calls.
        """
        # Render the Jinja template to the values file
        self.render_template(
            self.raw_render_template_values_path,
            self.raw_values_path,
            context={
                "raw_release_name": self.raw_release_name,
                "raw_chart_name": self.raw_chart_name,
                "raw_chart_repo": self.raw_chart_repo,
                "raw_chart_version": self.chart_version,
                "raw_namespace": namespace,
                "state": self.state,
                "deployment_mode": self.state.config.get("deployment_mode", "auto"),
                "cert_provider": self.cert_provider,
                "cert_email": self.cert_email,
                "cert_staging": "true" if self.cert_staging else "false",
                "customer": self.customer,
                "customer_main_domain": (
                    self.state.config.get("customer_main_domain")
                    if self.state else None
                ) or f"{self.customer}.{self.domain_name}",
                "domain_name": self.domain_name,
                "project_id": getattr(self, "project_id", None),
                "user_email": self.user_email,
                "secrets_cert_staging": "true" if self.cert_staging else "false",
                "secrets_cert_email": self.cert_email,
                "secrets_cert_region": (
                    self.state.config.get("secrets_cert_region")
                    if self.state else None
                ),
                "secrets_cert_api_url": (
                    self.state.config.get("secrets_cert_api_url")
                    if self.state else None
                ),
                "pdns_webhook_group_name": (
                    self.state.config.get("pdns_webhook_group_name")
                    if self.state else None
                ),
            },
        )

        # Pre-install: clean up any orphan ExternalSecret from older
        # kubectl-apply-based deploys. See the matching helper in
        # ExternalDNS for the rationale (helm 3-way merge conflicts
        # on server-side-defaulted fields like conversionStrategy).
        self._delete_orphan_externalsecret(
            namespace=namespace,
            name="hashicorp-cloudflare-api-token",
        )

        # Install via helm (NOT kubectl). The kube-core/raw chart
        # takes the values file and applies the listed manifests.
        from utils.raw_extras import raw_values_have_manifests
        if not raw_values_have_manifests(self.raw_values_path):
            return

        self.execute_command([
            "helm", "repo", "add", "kube-core", self.raw_chart_repo,
        ])
        self.execute_command([
            "helm", "repo", "update", "kube-core",
        ])
        self.execute_command([
            "helm", "upgrade", "-i", self.raw_release_name,
            "kube-core/raw",
            "--namespace", namespace,
            "--create-namespace",
            "--wait",
            "--take-ownership",  # adopt pre-existing manifests on
                                 # subsequent runs (when this run
                                 # already owns them)
            "--values", self.raw_values_path,
            "--kubeconfig", self.kube_config,
        ])
        logger.info(f"Installed extras for {namespace} via kube-core/raw helm release {self.raw_release_name}")

    def _install_pdns_webhook(self, namespace: str) -> None:
        logger.info(
            f"Installing cert-manager-webhook-pdns in {namespace}"
        )
        self.execute_command([
            "helm", "repo", "add",
            self.pdns_webhook_chart_repo_name,
            self.pdns_webhook_chart_repo,
        ])
        self.execute_command([
            "helm", "repo", "update",
            self.pdns_webhook_chart_repo_name,
        ])
        values_path = getattr(self, "pdns_webhook_values_path", None)
        if values_path and os.path.exists(values_path):
            helm_cmd = [
                "helm", "upgrade", "-i",
                self.pdns_webhook_deployment_name,
                self.pdns_webhook_chart_name,
                "--version", self.pdns_webhook_chart_version,
                "--namespace", namespace,
                "--wait",
                "--values", values_path,
                "--kubeconfig", self.kube_config,
            ]
        else:
            helm_cmd = [
                "helm", "upgrade", "-i",
                self.pdns_webhook_deployment_name,
                self.pdns_webhook_chart_name,
                "--version", self.pdns_webhook_chart_version,
                "--namespace", namespace,
                "--wait",
                "--kubeconfig", self.kube_config,
            ]
        self.execute_command(helm_cmd)
        logger.info(
            f"cert-manager-webhook-pdns installed as "
            f"{self.pdns_webhook_deployment_name} in {namespace}"
        )

    def _delete_orphan_externalsecret(self, namespace: str, name: str) -> None:
        """Delete an ExternalSecret that lacks helm ownership labels.

        Only acts on resources that are NOT yet owned by the helm
        release that would otherwise adopt them. See the matching
        helper in ExternalDNS for the full rationale.
        """
        import json as _json
        import subprocess as _sp

        def _run(cmd):
            proc = _sp.run(cmd, capture_output=True, text=True)
            return proc.returncode, proc.stdout, proc.stderr

        rc, out, _ = _run([
            "kubectl", "get", "externalsecret", name,
            "-n", namespace,
            "-o", "json",
            "--kubeconfig", self.kube_config,
        ])
        if rc != 0:
            logger.debug(
                f"_delete_orphan_externalsecret: {namespace}/{name} "
                f"not found, skipping cleanup"
            )
            return

        try:
            es = _json.loads(out)
        except _json.JSONDecodeError:
            logger.warning(
                f"_delete_orphan_externalsecret: could not parse "
                f"{namespace}/{name} JSON, skipping"
            )
            return

        labels = es.get("metadata", {}).get("labels", {}) or {}
        annotations = es.get("metadata", {}).get("annotations", {}) or {}

        managed_by_helm = labels.get("app.kubernetes.io/managed-by") == "Helm"
        owned_by_us = (
            annotations.get("meta.helm.sh/release-name") == self.raw_release_name
        )

        if managed_by_helm and owned_by_us:
            logger.debug(
                f"_delete_orphan_externalsecret: {namespace}/{name} "
                f"already owned by {self.raw_release_name}, skipping"
            )
            return

        target_name = (
            es.get("spec", {}).get("target", {}).get("name")
        )
        logger.info(
            f"_delete_orphan_externalsecret: deleting orphan "
            f"{namespace}/{name} (managed_by_helm={managed_by_helm}, "
            f"owned_by_us={owned_by_us})"
        )

        _run([
            "kubectl", "delete", "externalsecret", name,
            "-n", namespace,
            "--kubeconfig", self.kube_config,
            "--ignore-not-found",
        ])

        if target_name:
            _run([
                "kubectl", "delete", "secret", target_name,
                "-n", namespace,
                "--kubeconfig", self.kube_config,
                "--ignore-not-found",
            ])

        _run([
            "helm", "uninstall", self.raw_release_name,
            "-n", namespace,
            "--kubeconfig", self.kube_config,
            "--ignore-not-found",
        ])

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

    def render_values_file(self):
        """Render the values file from template"""
        logger.info("Rendering values file from template")
        try:
            context = {
                'chart_name': self.chart_name,
                'chart_repo': self.chart_repo,
                'chart_version': self.chart_version,
                'cert_manager_k8s_sa': self.service_account_name,
                'cloud_provider': self.cloud_provider,
                # NOTE: cert_provider / cert_email / cert_staging are
                # consumed by the traefik_lb chart (which mounts the
                # wildcard Certificate), NOT by the cert-manager chart
                # itself. The cert-manager chart's template_values.yaml
                # is a stock jetstack/cert-manager chart values file
                # and doesn't reference any of these fields. They are
                # therefore intentionally omitted from this context.
                # Secrets (secrets_cert_*) live in state.config and are
                # read directly by the kube-core/raw extras template
                # (template_values_extra.yaml) when it renders the
                # ExternalSecret.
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

    def render_pdns_webhook_values_file(self):
        """Render the cert-manager-webhook-pdns values file from template.

        Mirrors ``render_values_file()`` for the main cert-manager chart.
        Only called when ``cert_provider == "letsencrypt-pdns"``; the
        webhook chart's values come from this render. Same Jinja2
        template → values flow as the rest of the deployer.
        """
        logger.info("Rendering pdns webhook values file from template")
        try:
            context = {
                'chart_name': self.pdns_webhook_chart_name,
                'chart_repo': self.pdns_webhook_chart_repo,
                'chart_version': self.pdns_webhook_chart_version,
                'pdns_webhook_chart_version': self.pdns_webhook_chart_version,
                'customer_main_domain': (
                    self.state.config.get('customer_main_domain')
                    if self.state else None
                ) or f"{self.customer}.{self.domain_name}",
                # Allow CLI override of the webhook group name. Falls
                # back to the templated default
                # "pdns.acme.<customer_main_domain>".
                'pdns_webhook_group_name': (
                    self.state.config.get('pdns_webhook_group_name')
                    if self.state else None
                ),
            }

            output_dir = os.path.dirname(self.pdns_webhook_values_path)
            if not os.path.exists(output_dir):
                logger.info(f"Creating output directory: {output_dir}")
                os.makedirs(output_dir, exist_ok=True)

            self.render_template(
                self.pdns_webhook_render_template_values_path,
                self.pdns_webhook_values_path,
                context,
            )
            logger.info(
                f"Successfully rendered pdns webhook values file to "
                f"{self.pdns_webhook_values_path}"
            )
        except Exception as e:
            logger.error(f"Failed to render pdns webhook values file: {str(e)}")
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

        The stock jetstack/cert-manager ``template_values.yaml``
        contains helm expressions like ``{{ .Chart.Name }}`` in
        comment lines. Jinja2 treats ``{{ }}`` as a variable block
        and bails on the leading ``.``. This pre-processor wraps
        helm-style expressions in ``{% raw %}...{% endraw %}`` so
        the Jinja2 parser leaves them untouched. Plain Jinja2
        expressions (variables like ``{{ chart_name }}``) are
        evaluated normally. The user's template file is not
        modified — only the in-memory string we pass to Jinja2.
        """
        import re
        pattern = re.compile(
            r"\{\{[^}]*(?:\.([A-Z][A-Za-z0-9.]*)|template\s+\"[^\"]+\"\s+\.)[^}]*\}\}"
        )
        def _wrap(match: "re.Match[str]") -> str:
            return "{% raw %}" + match.group(0) + "{% endraw %}"
        return pattern.sub(_wrap, source)

    def run(self):
        """Main execution method"""
        logger.info(f"Starting Cert Manager deployment for customer: {self.customer}")
        try:
            # 1. Publish cert-manager secrets into Vault (so the
            #    ExternalSecret rendered by kube-core/raw can read
            #    them). We use state.config (collected by the wizard)
            #    as the source of truth — only the keys actually
            #    required by the chosen cert provider are pushed.
            self._publish_cert_secrets_to_vault()

            #
            # Render values file for the jetstack/cert-manager chart.
            # (Extras — ClusterIssuer / Certificate / ExternalSecret —
            # are rendered + installed via the kube-core/raw helm chart
            # inside deploy_service() → _install_raw_extras().)
            self.render_values_file()

            # Deploy cert-manager (helm chart + kube-core/raw extras).
            logger.info("Deploying cert-manager service")
            self.deploy_service(
                chart_repo_name=self.chart_repo_name,
                chart_repo=self.chart_repo,
                deployment_name=self.deployment_name,
                chart_name=self.chart_name,
                chart_version=self.chart_version,
                namespace=self.namespace,
                values_path=self.values_path
            )
            
            if self.cloud_provider == "self-managed" and self.cert_provider == "selfsigned":
                logger.info("Deploying cert-manager csi driver")
                self.deploy_service(
                    chart_repo_name=self.chart_repo_name,
                    chart_repo=self.chart_repo,
                    deployment_name=self.csi_driver_deployment_name,
                    chart_name=self.csi_driver_chart_name,
                    chart_version=self.csi_driver_chart_version,
                    namespace=self.namespace,
                    values_path=self.csi_driver_values_path
                )

            # 3. PowerDNS webhook — only when the chosen cert provider
            #    is PowerDNS. The webhook chart exposes the
            #    ``solverName: pdns`` solver config used by the LE
            #    ClusterIssuer rendered in traefik_lb. Install it
            #    AFTER cert-manager is up so the webhook can register
            #    itself with cert-manager's API.
            if self.cert_provider == "letsencrypt-pdns":
                logger.info("Deploying cert-manager-webhook-pdns")
                self.render_pdns_webhook_values_file()
                self._install_pdns_webhook(namespace=self.namespace)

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
            logger.info("Cert Manager deployment completed successfully")
            return "Cert Manager and Cluster Issuer deployed successfully"
            
        except Exception as e:
            logger.error(f"Deployment failed: {str(e)}")
            raise

    @classmethod
    def from_cli_args(cls, args):
        """Create a CertManager instance from CLI arguments"""
        logger.info("Creating CertManager instance from CLI arguments")
        return cls(
            chart_version=args.chart_version,
            customer=args.customer,
            domain_name=args.domain_name,
            metadata_collector=args.metadata_collector,
            user_email=args.user_email,
            cloud_provider=args.cloud_provider,
            project_id=args.project_id,
            aws_region=args.aws_region,
            cluster_name=args.cluster_name,
            kube_config_path=args.kube_config_path,
            platform_environment=getattr(args, 'environment', None),
            namespace=args.namespace,
            cert_provider=getattr(args, "cert_provider", None),
            cert_email=getattr(args, "cert_email", None),
            cert_staging=getattr(args, "cert_staging", False),
        )

if __name__ == "__main__":
    # Configure file logging if running as main script
    log_file = "cert_manager_deployment.log"
    file_handler = logging.FileHandler(log_file)
    file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    logger.addHandler(file_handler)
    logger.info(f"Starting Cert Manager deployment script, logging to {log_file}")
    
    parser = argparse.ArgumentParser(
        description="Cert Manager Deployment Tool",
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
        help='Chart version for cert-manager'
    )
    required_args.add_argument(
        '--user_email',
        required=True,
        help='Email address for Let\'s Encrypt registration'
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
        '--aws_region',
        help='AWS region (required for AWS cloud provider)'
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
        default='cert-manager',
        help='Kubernetes namespace for deployment (default: cert-manager)'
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
        logger.info(f"Deploying Cert Manager for customer: {args.customer}")
        logger.info(f"Cloud provider: {args.cloud_provider}")
        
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
        logger.info("Creating CertManager instance")
        manager = CertManager.from_cli_args(args)
        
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
        logger.info("Cert Manager deployment script completed")

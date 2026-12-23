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
from utils.helm_utils import add_or_keep_helm_repo
from utils.environment_profiles import ENVIRONMENTS, resolve_environment, service_size

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger('external_dns_deployer')

class ExternalDNS:
    def __init__(self, chart_version, customer, external_dns_domain_filters, metadata_collector, cloud_provider, domain_name,
                 project_id=None, cluster_name=None, kube_config_path=None, namespace="external-dns", dry_run=False, platform_environment=None,
                 # These four are read by render_values_file and
                 # forwarded into the template context. The actual
                 # credentials (secrets_dns_*) live in state.config and
                 # are read directly by the template.
                 dns_provider=None, dns_zone=None, dns_policy=None, dns_extra_args=None,
                 # The DeploymentState object — needed by the kube-core/raw
                 # extras template (ExternalSecret references Vault via
                 # `state.config.customer`). cli/main.py passes this in
                 # when constructing the deployer.
                 state=None,
                 # kube-core/raw is a generic helm chart that applies
                 # arbitrary K8s resources from a list (Values.manifests).
                 # We use it for the ExternalSecret that syncs the DNS
                 # provider keys from Vault into a K8s Secret.
                 raw_chart_name="external-dns-extras",
                 raw_chart_repo="https://kube-core.github.io/helm-charts"):
        self.deployment_environment = "infrastructure"
        self.namespace = namespace
        self.customer = customer
        self.domain_name = domain_name
        self.cloud_provider = cloud_provider
        # DNS provider config (non-secret knobs) — read by the chart's
        # template_values.yaml via these fields. Actual creds live in
        # ``state.config['secrets_dns_*']`` and are read by the
        # template directly (no in-deployer copies).
        self.dns_provider = dns_provider or self._default_provider_for_cloud(cloud_provider)
        self.dns_zone = dns_zone or domain_name
        self.dns_policy = dns_policy or "upsert-only"
        self.dns_extra_args = list(dns_extra_args or []) if dns_extra_args else []
        self.external_dns_domain_filters = [external_dns_domain_filters] if isinstance(external_dns_domain_filters, str) else external_dns_domain_filters
        self.metadata_collector = metadata_collector
        self.dry_run = dry_run
        self.platform_environment = resolve_environment(platform_environment, cloud_provider)
        self.size = service_size("external_dns", self.platform_environment)
        self.state = state

        # kube-core/raw helm chart attributes — used by
        # _install_raw_extras() to install the ExternalSecret (DNS
        # provider keys) as a K8s manifest list, instead of kubectl.
        self.raw_chart_name = raw_chart_name
        self.raw_chart_repo = raw_chart_repo
        self.raw_release_name = "external-dns-extras"
        self.raw_values_path = "charts/infra_services_charts/external_dns/values_extra.yaml"
        self.raw_render_template_values_path = "charts/infra_services_charts/external_dns/template_values_extra.yaml"

        self.secret_file = str(vault_structure_path(customer))
        if not os.path.exists(self.secret_file):
            raise FileNotFoundError(f"Secret file not found: {self.secret_file}")
        
        # Service specific
        self.chart_version = chart_version
        self.deployment_name = "external-dns"
        self.chart_repo_name = "external-dns"
        self.chart_name = "external-dns/external-dns"
        self.chart_repo = "https://kubernetes-sigs.github.io/external-dns/"
        self.values_path = "charts/infra_services_charts/external_dns/values.yaml"
        self.render_template_values_path = "charts/infra_services_charts/external_dns/template_values.yaml"
        # Platform domain used for DNS record exclusions (e.g. DKIM TXT records)
        self.customer_main_domain = f"{self.customer}.{self.domain_name}"
        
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
                self.external_dns_k8s_sa = f"external-dns-k8s-sa@{self.project_id}.iam.gserviceaccount.com"
                logger.info(f"Configured for GCP with project ID: {self.project_id}")
            elif self.cloud_provider == "aws":  # Leave for future clouds. Not supported yet
                self.external_dns_k8s_sa = "arn:aws:iam::689791349879:role/external-dns-role" #TODO: change to be able to provide by CLI args
                self.project_id = None
                self.aws_region = None #TODO: Add in render
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                logger.info(f"Configured for AWS with cluster: {self.cluster_name}")
            elif self.cloud_provider == "azure":  # Leave for future clouds. Not supported yet
                self.service_account_name = None
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                logger.info(f"Configured for Azure with cluster: {self.cluster_name}")
            elif self.cloud_provider == "self-managed": 
                self.service_account_name = None
                self.project_id = None
                self.external_dns_k8s_sa = None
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

    @staticmethod
    def _default_provider_for_cloud(cloud_provider: str) -> str:
        """Return the default external-dns ``provider:`` value for a cloud.

        Mirrors the defaults in :mod:`cli.dns_providers` so the deployer
        remains usable even when the wizard hasn't been re-run.
        """
        return {
            "gcp": "google",
            "aws": "aws",
            "azure": "azure",
            "self-managed": "coredns",
        }.get(cloud_provider, "coredns")

    def _validate_template_paths(self):
        """Validate that all required template files exist"""
        template_path = Path(self.render_template_values_path)
        if not template_path.exists():
            logger.error(f"Template file not found: {template_path}")
            raise FileNotFoundError(f"Template file not found: {template_path}")
        logger.debug(f"Template file validated: {template_path}")

    def deploy_service(self, chart_repo_name, chart_repo, deployment_name, chart_name, chart_version, namespace, values_path):
        """Deploy a Helm chart service.

        Order matters: the kube-core/raw extras (which carry the
        ExternalSecret with the DNS provider API keys) MUST be
        installed BEFORE the helm chart so that the K8s Secret
        populated by External Secrets Operator is ready by the time
        the external-dns pod starts.
        """
        logger.info(f"Deploying {deployment_name} in namespace {namespace}")

        # Check if values file exists
        if not os.path.exists(values_path):
            logger.error(f"Values file not found: {values_path}")
            raise FileNotFoundError(f"Values file not found: {values_path}")

        try:
            # 1) Pre-flight extras: install the ExternalSecret via
            #    kube-core/raw BEFORE the helm chart.
            self._install_raw_extras(namespace=namespace)

            # 2) Properly add and update the Helm repo (kubernetes-sigs external-dns is a classic Helm repo)
            add_or_keep_helm_repo(chart_repo_name, chart_repo)
            self.execute_command(["helm", "repo", "update", chart_repo_name])

            # 3) Formulate the Helm upgrade command properly as a list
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

    # ------------------------------------------------------------------
    # Phase 2 inline: publish secrets_dns_* to Vault
    # ------------------------------------------------------------------


    # ------------------------------------------------------------------
    # ExternalSecret manifest (Vault → K8s Secret sync)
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

    def _install_raw_extras(self, namespace: str) -> None:
        """Render the ExternalSecret as a K8s resource and install
        via the generic ``kube-core/raw`` helm chart. Same effect as
        the old ``kubectl apply -f`` path, but entirely in helm land.
        """
        self.render_template(
            self.raw_render_template_values_path,
            self.raw_values_path,
            context={
                "raw_release_name": self.raw_release_name,
                "raw_namespace": namespace,
                "state": self.state,
                # Provider-aware template renders only the data
                # entries the chosen provider actually needs.
                "dns_provider": self.dns_provider,
            },
        )

        # If a pre-existing ExternalSecret lives in this namespace
        # without helm ownership labels (e.g. it was created by an
        # older ``kubectl apply`` based deploy), delete it before we
        # install. Otherwise helm's 3-way merge hits field-level
        # conflicts on .spec.data (server-side-defaulted fields like
        # conversionStrategy / decodingStrategy disagree with our
        # values) and refuses to apply. We only delete if the resource
        # is NOT already owned by our helm release — we don't want to
        # wipe a working setup on every re-run.
        self._delete_orphan_externalsecret(
            namespace=namespace,
            name="hashicorp-external-dns-secrets",
        )

        from utils.raw_extras import raw_values_have_manifests
        if not raw_values_have_manifests(self.raw_values_path):
            return

        self.execute_command([
            "helm", "repo", "add", "kube-core", self.raw_chart_repo,
        ])
        self.execute_command(["helm", "repo", "update", "kube-core"])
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
        logger.info(
            f"Installed ExternalSecret for {namespace} via kube-core/raw "
            f"helm release {self.raw_release_name}"
        )

    def _delete_orphan_externalsecret(self, namespace: str, name: str) -> None:
        """Delete an ExternalSecret that lacks helm ownership labels.

        Only acts on resources that are NOT yet owned by the helm
        release that would otherwise adopt them. We do this by
        inspecting the live object's ``app.kubernetes.io/managed-by``
        label and the ``meta.helm.sh/release-name`` annotation.

        We also delete the K8s Secret the ExternalSecret manages
        (target.name) so helm can recreate it cleanly — otherwise the
        Secret's owner is still the orphan ExternalSecret.
        """
        import json as _json
        import subprocess as _sp

        def _run(cmd):
            proc = _sp.run(cmd, capture_output=True, text=True)
            return proc.returncode, proc.stdout, proc.stderr

        # 1. Look up the ExternalSecret.
        rc, out, _ = _run([
            "kubectl", "get", "externalsecret", name,
            "-n", namespace,
            "-o", "json",
            "--kubeconfig", self.kube_config,
        ])
        if rc != 0:
            # Doesn't exist yet — nothing to clean up.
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
            # Already owned by our release; leave it alone so the
            # helm upgrade adopts any in-place changes.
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

        # 2. Delete the ExternalSecret first (it owns the Secret).
        _run([
            "kubectl", "delete", "externalsecret", name,
            "-n", namespace,
            "--kubeconfig", self.kube_config,
            "--ignore-not-found",
        ])

        # 3. Delete the target K8s Secret so helm can recreate it
        #    cleanly without owner-reference conflicts.
        if target_name:
            _run([
                "kubectl", "delete", "secret", target_name,
                "-n", namespace,
                "--kubeconfig", self.kube_config,
                "--ignore-not-found",
            ])

        # 4. If a stale helm release is half-installed from a previous
        #    failed attempt, uninstall it so the upgrade starts fresh.
        _run([
            "helm", "uninstall", self.raw_release_name,
            "-n", namespace,
            "--kubeconfig", self.kube_config,
            "--ignore-not-found",
        ])

    def deploy_extra_service(self, extra_value_path, namespace):
        """DEPRECATED: extras now installed via the generic
        ``kube-core/raw`` helm chart (see :meth:`_install_raw_extras`).
        """
        raise NotImplementedError(
            "deploy_extra_service is deprecated; extras are installed "
            "via _install_raw_extras"
        )


        """Deploy additional Kubernetes resources.

        The ExternalSecret is applied BEFORE the helm install (so the
        K8s Secret is populated when the pod starts). But at that
        point the chart's ``--create-namespace`` flag hasn't run
        yet, so the namespace may not exist. We create it here
        idempotently (dry-run + apply) so the apply always succeeds.
        """
        logger.info(f"Deploying extra resources from {extra_value_path} in namespace {namespace}")

        if not os.path.exists(extra_value_path):
            logger.error(f"Extra values file not found: {extra_value_path}")
            raise FileNotFoundError(f"Extra values file not found: {extra_value_path}")

        try:
            # Idempotent namespace create. --dry-run=client outputs
            # a manifest; piping to apply creates the namespace or
            # no-ops if it already exists.
            self.execute_command([
                "kubectl", "create", "namespace", namespace,
                "--dry-run=client", "-o", "yaml",
            ])
            self.execute_command([
                "kubectl", "apply", "-f", extra_value_path,
                "--namespace", namespace,
            ])
            logger.info(f"Successfully deployed extra resources in namespace {namespace}")
        except Exception as e:
            logger.error(f"Failed to deploy extra resources: {str(e)}")
            raise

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
            # Format domain filters for YAML
            domain_filters_yaml = "[\"{}\"".format("\", \"".join(self.external_dns_domain_filters)) + "]"

            # Format the extra args list for the YAML template. The
            # template renders this as a Jinja list directly.
            import json as _json
            extra_args_yaml = _json.dumps(self.dns_extra_args) if self.dns_extra_args else "[]"

            context = {
                'chart_name': self.chart_name,
                'chart_repo': self.chart_repo,
                'chart_version': self.chart_version,
                'project_id': self.project_id,
                'external_dns_domain_filters': domain_filters_yaml,
                'external_dns_k8s_sa': self.external_dns_k8s_sa,
                'customer_main_domain': self.customer_main_domain,
                'cloud_provider': self.cloud_provider,
                # DNS provider config (non-secret knobs only)
                'dns_provider': self.dns_provider,
                'dns_extra_args': extra_args_yaml,
                'dns_policy': self.dns_policy,
                'dns_zone': self.dns_zone,
                'txt_prefix': getattr(self, 'txt_prefix', None),
                'vault_secret_path': f"customer/{self.customer}/external-dns",
                # NOTE: secrets_dns_* keys are NOT passed into the
                # chart's template_values.yaml context. That file is
                # stock kubernetes-sigs/external-dns values and does
                # not reference them. The actual credentials are read
                # from Vault by the kube-core/raw ExternalSecret
                # template (template_values_extra.yaml) using
                # `state.config`. The deployer does not need to
                # carry copies of them.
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

    # ------------------------------------------------------------------
    # Vault publishing (Phase 2 inline)
    # ------------------------------------------------------------------

    def _live_txt_prefix(self):
        """``txtPrefix`` of the installed release; the new prefix only when no release exists.

        When the release cannot be read, keep the old format (None): it is safe for
        existing records, and the next upgrade migrates them.
        """
        from utils.dns_ownership import TXT_PREFIX

        try:
            result = subprocess.run(["helm", "get", "values", self.deployment_name, "-n", self.namespace,
                                     "-o", "json", "--kubeconfig", self.kube_config],
                                    capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode != 0:
            return TXT_PREFIX if "release: not found" in (result.stderr or "") else None
        try:
            return (json.loads(result.stdout or "{}") or {}).get("txtPrefix")
        except (ValueError, AttributeError):
            return None

    def _migrate_txt_ownership(self) -> None:
        """Create ownership records under ``TXT_PREFIX`` before external-dns starts using it."""
        from utils import dns_ownership

        if self.dry_run:
            logger.info("ExternalDNS: dry run, skipping ownership record migration.")
            return
        domain = self.dns_zone or self.domain_name
        if self.dns_provider == "google":
            dns = dns_ownership.GoogleCloudDns(self.project_id, domain)
        elif self.dns_provider == "cloudflare":
            token = (self.state.config.get("secrets_dns_api_token") if self.state else None)
            if not token:
                raise RuntimeError("ExternalDNS: Cloudflare API token missing, cannot migrate ownership records")
            dns = dns_ownership.CloudflareDns(token, domain)
        else:
            raise RuntimeError(f"ownership record migration is not available for provider '{self.dns_provider}'")
        created = dns_ownership.migrate(dns, dns_ownership.wanted_hosts(self.kube_config), "external-dns",
                                         self.external_dns_domain_filters)
        logger.info(f"ExternalDNS: {len(created)} ownership records created under the new prefix.")

    def _publish_dns_secrets_to_vault(self) -> None:
        """Push external-dns secrets into Vault so the ExternalSecret
        rendered by ``_install_raw_extras`` can read them.

        Source of truth: ``state.config['secrets_dns_*']`` (collected
        by the wizard in Phase 4). Only keys required by the chosen
        DNS provider are pushed — the catalog at
        ``cli.dns_providers.ALL_PROVIDERS`` maps provider slug →
        required inputs.
        """
        if not self.state:
            logger.warning(
                "ExternalDNS: no state attached, skipping Vault publish."
            )
            return

        # Lazy import — avoid pulling CustomerSecretManager at module
        # load time (heavy dependency chain).
        from utils.customer_secret_manager_operations import (
            CustomerSecretManager,
        )

        # Find the chosen provider in the catalog.
        provider_slug = (self.state.config.get("secrets_dns_provider")
                         or self._default_provider_for_cloud(self.cloud_provider))
        try:
            from cli.dns_providers import ALL_PROVIDERS
            provider = next(
                p for p in ALL_PROVIDERS if p.slug == provider_slug
            )
        except (ImportError, StopIteration):
            logger.warning(
                f"ExternalDNS: provider '{provider_slug}' not found in "
                f"catalog, skipping Vault publish."
            )
            return

        # Collect every secret_dns_* key required by the provider.
        secrets_to_publish: dict[str, str] = {}
        for inp in provider.required_inputs:
            value = self.state.config.get(f"secrets_dns_{inp.key}")
            if value:
                secrets_to_publish[inp.key] = str(value)

        if not secrets_to_publish:
            logger.info(
                "ExternalDNS: no DNS secrets to publish (coredns or "
                "empty provider config)."
            )
            return

        # publish_extra_secrets is a staticmethod — no need to
        # instantiate CustomerSecretManager (which would run a heavy
        # init chain that needs repo URLs, git tokens, etc.).
        ok = CustomerSecretManager.publish_extra_secrets(
            service_name="external-dns",
            secrets=secrets_to_publish,
            kube_config_path=self.kube_config,
            customer=self.customer,
        )
        if not ok:
            raise RuntimeError(
                "ExternalDNS: failed to publish DNS secrets to Vault"
            )
        logger.info(
            f"ExternalDNS: published {len(secrets_to_publish)} keys to "
            f"Vault under external-dns/"
        )

    def run(self):
        """Main execution method"""
        logger.info(f"Starting External DNS deployment for customer: {self.customer}")
        try:
            # 1. Publish external-dns secrets into Vault (so the
            #    ExternalSecret rendered by kube-core/raw can read
            #    them). Source of truth: state.config['secrets_dns_*']
            #    collected by the wizard in Phase 4.
            self._publish_dns_secrets_to_vault()

            # Existing records keep their owner under the new TXT prefix.
            # If that fails, keep the prefix the running release uses so
            # external-dns does not lose ownership of existing records.
            from utils.dns_ownership import TXT_PREFIX
            self.txt_prefix = TXT_PREFIX
            try:
                self._migrate_txt_ownership()
            except Exception as exc:
                self.txt_prefix = self._live_txt_prefix()
                logger.warning(
                    f"ExternalDNS: ownership record migration failed ({exc}). Keeping TXT prefix "
                    f"{self.txt_prefix!r}; run the external_dns upgrade again once DNS access works."
                )

            # Deployment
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
                "customer_main_domain": f"{self.customer}.{self.domain_name}",
                "deployment_environment": self.deployment_environment,
                "deployment_name": self.deployment_name,
                "chart_name": self.chart_name,
                "chart_version": self.chart_version,
                "app_name": self.app_name,
                "app_version": app_version,
                "deploy_date": datetime.now().strftime("%Y-%m-%d"),
                "cloud_provider": self.cloud_provider
            }
            
            logger.info("Adding deployment record to metadata collector")
            self.metadata_collector.add_deployment_record(deployment_record)
            logger.info("External DNS deployment completed successfully")
            return "External DNS deployed successfully"
        except Exception as e:
            logger.error(f"Deployment failed: {str(e)}")
            raise
        
    @classmethod
    def from_cli_args(cls, args):
        """Create an ExternalDNS instance from CLI arguments"""
        logger.info("Creating ExternalDNS instance from CLI arguments")
        return cls(
            chart_version=args.chart_version,
            customer=args.customer,
            external_dns_domain_filters=args.external_dns_domain_filters,
            metadata_collector=args.metadata_collector,
            cloud_provider=args.cloud_provider,
            project_id=args.project_id,
            cluster_name=args.cluster_name,
            domain_name=args.domain_name,
            kube_config_path=args.kube_config_path,
            platform_environment=getattr(args, 'environment', None),
            namespace=args.namespace,
            dns_provider=getattr(args, "dns_provider", None),
            dns_zone=getattr(args, "dns_zone", None),
            dns_policy=getattr(args, "dns_policy", None),
        )

if __name__ == "__main__":
    # Configure file logging if running as main script
    log_file = "external_dns_deployment.log"
    file_handler = logging.FileHandler(log_file)
    file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    logger.addHandler(file_handler)
    logger.info(f"Starting External DNS deployment script, logging to {log_file}")
    
    parser = argparse.ArgumentParser(
        description="External DNS Deployment Tool",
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
        help='Chart version for external-dns'
    )
    required_args.add_argument(
        '--domain_name',
        required=True,
        help='Domain name for the customer'
    )
    required_args.add_argument(
        '--external_dns_domain_filters',
        required=True,
        nargs='+',
        help='Domain filters for external DNS (space-separated list)'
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
        default='external-dns',
        help='Kubernetes namespace for deployment (default: external-dns)'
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
        logger.info(f"Deploying External DNS for customer: {args.customer}")
        logger.info(f"Cloud provider: {args.cloud_provider}")
        logger.info(f"Domain filters: {args.external_dns_domain_filters}")
        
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
        logger.info("Creating ExternalDNS manager instance")
        manager = ExternalDNS.from_cli_args(args)
        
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
        logger.info("External DNS deployment script completed")

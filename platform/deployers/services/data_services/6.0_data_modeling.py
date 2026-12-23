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
from utils.environment_profiles import ENVIRONMENTS, resolve_environment, service_size

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger('data_modeling_deployer')

class PlatformDataModeling:
    def __init__(self, chart_version, customer, metadata_collector, cloud_provider, domain_name,
                 project_id=None, cluster_name=None, kube_config_path=None,
                 namespace="data-modeling", dry_run=False, platform_environment=None,
                 code_server_image=None, jupyterlab_image=None, bi_system=None,
                 airflow_mcp_enabled=False, mcp_hub_enabled=False, git_provider=None, dwh_type=None):
        self.deployment_environment = "data-services"
        self.cloud_provider = cloud_provider
        self.dwh_type = dwh_type or ""
        self.state = None
        self.domain_name = domain_name
        self.namespace = namespace
        self.customer = customer
        self.metadata_collector = metadata_collector
        self.dry_run = dry_run
        self.platform_environment = resolve_environment(platform_environment, cloud_provider)
        self.size = service_size("data_modeling", self.platform_environment)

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
                self.data_modeling_k8s_sa = f"data-modeling-k8s-sa@{self.project_id}.iam.gserviceaccount.com"
                logger.info(f"Configured for GCP with project ID: {self.project_id}")
            elif self.cloud_provider == "aws":
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                self.data_modeling_k8s_sa = None
                logger.info(f"Configured for AWS with cluster: {self.cluster_name}")
            elif self.cloud_provider == "azure":
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                self.data_modeling_k8s_sa = None
                logger.info(f"Configured for Azure with cluster: {self.cluster_name}")
            elif self.cloud_provider == "self-managed":
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                self.data_modeling_k8s_sa = None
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
        self.ingress_host = f"ide.{self.customer_root_domain}"
        self.data_services_admin_email = f"root-fast2dev-ide-admin@{self.customer_root_domain}"
        self.oauth_realm_url = f"https://login.{self.customer_root_domain}/realms/{self.customer}"
        self.oauth_auth_url = f"https://login.{self.customer_root_domain}/realms/{self.customer}/protocol/openid-connect/auth"
        self.oauth_userinfo_url = f"https://login.{self.customer_root_domain}/realms/{self.customer}/protocol/openid-connect/userinfo"
        self.oauth_token_url = f"https://login.{self.customer_root_domain}/realms/{self.customer}/protocol/openid-connect/token"
        self.oauth_callback_url = f"https://{self.ingress_host}/hub/oauth_callback"
        self.mcp_hub_enabled = bool(mcp_hub_enabled)
        self.mcp_hub_url = f"https://data-mcp-hub.{self.customer_root_domain}/mcp" if self.mcp_hub_enabled else ""
        self.mcp_git_provider = (git_provider or "").lower()
        self.superset_mcp_enabled = (bi_system or "").lower() == "superset" and not self.mcp_hub_enabled
        self.superset_mcp_url = f"https://bi.{self.customer_root_domain}/mcp" if self.superset_mcp_enabled else ""
        self.airflow_mcp_enabled = bool(airflow_mcp_enabled) and not self.mcp_hub_enabled
        airflow_base_url = f"https://airflow.{self.customer_root_domain}"
        self.airflow_mcp_url = f"{airflow_base_url}/mcp/v1/" if self.airflow_mcp_enabled else ""
        self.airflow_mcp_token_url = f"{airflow_base_url}/auth/token" if self.airflow_mcp_enabled else ""

        # Chart versions
        self.data_modeling_chart_version = chart_version
        # User-pod images (code-server default, jupyterlab second flavour).
        # Defaults split the legacy "fast2dev-modeling-ide" image into two new tags.
        self.data_modeling_app_name, self.data_modeling_app_version = (
            self._parse_image_ref(code_server_image, "docker.io/m7xlab/fast2dev-modeling-code-server", "v4.151.0-1.3.0")
        )
        self.data_modeling_jlab_app_name, self.data_modeling_jlab_app_version = (
            self._parse_image_ref(jupyterlab_image, "docker.io/m7xlab/fast2dev-modeling-jupyterlab", "v2026-11-16-1.1.0")
        )
        # Chart-managed sub-image tags follow chart 4.4.1 defaults (hardcoded in template_values.yaml).
        # CA bundle mount is gated in template_values.yaml on cloud_provider + dns_provider.

        # Deployment names
        self.data_modeling_deployment_name = "data-modeling-hub"

        # Chart repositories
        self.data_modeling_chart_repo_name = "jupyterhub"
        self.data_modeling_chart_name = "jupyterhub/jupyterhub"
        self.data_modeling_chart_repo = "https://jupyterhub.github.io/helm-chart/"

        # Values paths
        self.data_modeling_values_path = "charts/data_services_charts/data_modeling/values.yaml"
        self.data_modeling_render_template_values_path = "charts/data_services_charts/data_modeling/template_values.yaml"
        self.data_modeling_extra_values_path = "charts/data_services_charts/data_modeling/values_extra.yaml"
        self.data_modeling_extra_render_template_values_path = "charts/data_services_charts/data_modeling/template_values_extra.yaml"

        # MetadataCollection
        self.app_name = self.data_modeling_chart_name.split('/')[1]

        # Validate template paths
        self._validate_template_paths()


    def _dns_provider(self):
        state = getattr(self, "state", None)
        return (state.config.get("secrets_dns_provider") or "") if state is not None else ""
    def _validate_template_paths(self):
        """Validate that all required template files exist"""
        required_paths = [
            self.data_modeling_render_template_values_path,
            self.data_modeling_extra_render_template_values_path
        ]
        for path in required_paths:
            template_path = Path(path)
            if not template_path.exists():
                logger.error(f"Template file not found: {template_path}")
                raise FileNotFoundError(f"Template file not found: {template_path}")
            logger.debug(f"Template file validated: {template_path}")

    def _add_or_keep_helm_repo(self, chart_repo_name, chart_repo):
        """Add a Helm repo, tolerating 'already exists' (exit 1) as success.

        `helm repo add <name> <url>` returns non-zero if the name is already in the
        local repo list. The repo URL is unchanged in that case, so we just skip and
        proceed to `helm repo update`.
        """
        cmd = ["helm", "repo", "add", chart_repo_name, chart_repo]
        cmd_str = ' '.join(cmd)
        if self.dry_run:
            logger.info(f"[DRY-RUN] Would execute: {cmd_str}")
            print(f"[DRY-RUN] Would execute: {cmd_str}")
            return
        logger.debug(f"Executing command: {cmd_str}")
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode == 0:
            logger.debug(f"Command output: {result.stdout}")
            return
        combined = (result.stderr or result.stdout or "").strip()
        if "already exists" in combined.lower():
            logger.info(f"Helm repo '{chart_repo_name}' already exists; reusing it")
            return
        logger.error(f"Command failed: {cmd_str}")
        logger.error(f"Status code: {result.returncode}")
        logger.error(f"Output: {result.stdout}")
        logger.error(f"Error: {result.stderr}")
        raise Exception(f"Execution failed for command {cmd_str}: {combined}")

    def _wait_for_pods_ready(self, label_selector, namespace, timeout_seconds=300, poll_interval=5):
        """Poll `kubectl get pods -o jsonpath` until all matching pods are Ready.

        Replaces `kubectl wait --for=condition=ready` whose streaming watch can hang
        silently, leaving the parent Python's `subprocess.run` blocked on `wait4`
        past the declared timeout. Polling uses HTTP GETs only — no streams.
        """
        if self.dry_run:
            return
        from utils.helm_utils import MIN_POD_READY_TIMEOUT_S
        timeout_seconds = max(timeout_seconds, MIN_POD_READY_TIMEOUT_S)
        deadline = time.monotonic() + timeout_seconds
        last_status = ""
        while time.monotonic() < deadline:
            cmd = [
                "kubectl", "get", "pods",
                "-n", namespace,
                "-l", label_selector,
                "-o", "jsonpath={range .items[*]}{.metadata.name}={.status.conditions[?(@.type==\"Ready\")].status} {.status.phase}{\"\\n\"}{end}",
                "--kubeconfig", self.kube_config,
            ]
            try:
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            except subprocess.TimeoutExpired:
                logger.warning("kubectl get pods timed out; retrying")
                time.sleep(poll_interval)
                continue
            if result.returncode != 0:
                logger.warning("kubectl get pods failed: %s", (result.stderr or "").strip())
                time.sleep(poll_interval)
                continue
            lines = [ln.strip() for ln in result.stdout.splitlines() if ln.strip()]
            if not lines:
                last_status = "no matching pods yet"
                time.sleep(poll_interval)
                continue
            all_ready = True
            summary = []
            for line in lines:
                parts = line.split()
                if len(parts) != 2:
                    all_ready = False
                    summary.append(line)
                    continue
                name_status, phase = parts
                ready_flag = "ready" if name_status.endswith("=True") else "not-ready"
                pod_name = name_status.rsplit("=", 1)[0]
                summary.append(f"{pod_name}={phase}/{ready_flag}")
                if phase not in ("Running", "Succeeded") or not name_status.endswith("=True"):
                    all_ready = False
            last_status = "; ".join(summary)
            if all_ready:
                logger.info("All pods ready: %s", last_status)
                return
            logger.info("Waiting: %s", last_status)
            time.sleep(poll_interval)
        raise TimeoutError(
            f"Pods matching {label_selector!r} in {namespace!r} not Ready after "
            f"{timeout_seconds}s. Last status: {last_status}"
        )

    def _wait_for_rollouts(self, release_name, namespace, timeout_seconds=600, poll_interval=5):
        """Poll the release's Deployments until each has rolled out.

        `helm --wait` also waits for the continuous image-puller DaemonSet, which is
        only ready once every node has pulled the IDE images. A new multi-GB image
        then outlasts the Helm timeout although the hub is already serving.
        """
        if self.dry_run:
            return
        deadline = time.monotonic() + timeout_seconds
        last_status = ""
        while time.monotonic() < deadline:
            cmd = [
                "kubectl", "get", "deployments",
                "-n", namespace,
                "-l", f"app.kubernetes.io/instance={release_name}",
                "-o", "jsonpath={range .items[*]}{.metadata.name} {.metadata.generation} {.status.observedGeneration} {.spec.replicas} {.status.updatedReplicas} {.status.availableReplicas}{\"\\n\"}{end}",
                "--kubeconfig", self.kube_config,
            ]
            try:
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            except subprocess.TimeoutExpired:
                last_status = "kubectl get deployments timed out"
                logger.warning("%s; retrying", last_status)
                time.sleep(poll_interval)
                continue
            if result.returncode != 0:
                last_status = f"kubectl error: {(result.stderr or '').strip()}"
                logger.warning("kubectl get deployments failed: %s", last_status)
                time.sleep(poll_interval)
                continue
            lines = [ln.split() for ln in result.stdout.splitlines() if ln.strip()]
            if not lines:
                last_status = "no deployments yet"
                time.sleep(poll_interval)
                continue
            pending = []
            for parts in lines:
                name, generation, observed, wanted, updated, available = (parts + ["0"] * 6)[:6]
                if observed != generation or updated != wanted or available != wanted:
                    pending.append(f"{name} {available}/{wanted}")
            if not pending:
                logger.info("Rolled out: %s", ", ".join(p[0] for p in lines))
                return
            last_status = "; ".join(pending)
            logger.info("Waiting for rollout: %s", last_status)
            time.sleep(poll_interval)
        raise TimeoutError(
            f"Deployments of {release_name!r} in {namespace!r} not rolled out after "
            f"{timeout_seconds}s: {last_status}"
        )

    @staticmethod
    def _parse_image_ref(ref, default_name, default_tag):
        """Split "registry/repo:tag" into (name, tag). Returns the given defaults on None."""
        if not ref:
            return default_name, default_tag
        # Last colon separates tag, but only if it appears after the last '/'.
        last_slash = ref.rfind('/')
        last_colon = ref.rfind(':')
        if last_colon > last_slash:
            return ref[:last_colon], ref[last_colon + 1:]
        return ref, default_tag

    def deploy_service(self, chart_repo_name, chart_repo, deployment_name, chart_name, chart_version, namespace, values_path):
        """Deploy a Helm chart service"""
        logger.info(f"Deploying {deployment_name} in namespace {namespace}")
        # Check if values file exists
        if not os.path.exists(values_path):
            logger.error(f"Values file not found: {values_path}")
            raise FileNotFoundError(f"Values file not found: {values_path}")
        try:
            # Properly add and update the Helm repo. `helm repo add` exits 1 if the
            # name already exists locally — treat that as success and continue.
            self._add_or_keep_helm_repo(chart_repo_name, chart_repo)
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

    def deploy_extra_resources(self):
        """Deploy additional Kubernetes resources from extra values file"""
        logger.info(f"Deploying extra resources from {self.data_modeling_extra_values_path} in namespace {self.namespace}")
        # Check if extra values file exists
        if not os.path.exists(self.data_modeling_extra_values_path):
            logger.error(f"Extra values file not found: {self.data_modeling_extra_values_path}")
            raise FileNotFoundError(f"Extra values file not found: {self.data_modeling_extra_values_path}")
        try:
            kubectl_command = [
                "kubectl", "apply", "-f", self.data_modeling_extra_values_path, 
                "--namespace", self.namespace,
                "--kubeconfig", self.kube_config
            ]
            self.execute_command(kubectl_command)
            logger.info(f"Successfully deployed extra resources in namespace {self.namespace}")
        except Exception as e:
            logger.error(f"Failed to deploy extra resources: {str(e)}")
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

    def render_data_modeling_hub_values_file(self, oauth_client_id, oauth_client_secret, oauth_callback_url, oauth_auth_url, oauth_token_url, oauth_userinfo_url, oauth_client_secret_token, data_modeling_psql_username, data_modeling_psql_database, data_modeling_psql_password, data_modeling_psql_host, data_modeling_psql_port, data_modeling_app_name, data_modeling_app_version, git_user_mail):
        """Render the Data Modeling Hub values file from template"""
        logger.info("Rendering Data Modeling Hub values file from template")
        try:
            context = {
                'customer': self.customer,
                'customer_root_domain': self.customer_root_domain,
                'domain_name': self.domain_name,
                'cloud_provider': self.cloud_provider,
                'dns_provider': self._dns_provider(),
                'chart_name': self.data_modeling_chart_repo_name,
                'chart_repo': self.data_modeling_chart_repo,
                'chart_version': self.data_modeling_chart_version,
                'oauth_client_id': oauth_client_id,
                'oauth_client_secret': oauth_client_secret,
                'oauth_callback_url': oauth_callback_url,
                'oauth_auth_url': oauth_auth_url,
                'oauth_token_url': oauth_token_url,
                'oauth_userinfo_url': oauth_userinfo_url,
                'oauth_client_secret_token': oauth_client_secret_token,
                'data_modeling_psql_username': data_modeling_psql_username,
                'data_modeling_psql_database': data_modeling_psql_database,
                'data_modeling_psql_password': data_modeling_psql_password,
                'data_modeling_psql_host': data_modeling_psql_host,
                'data_modeling_psql_port': data_modeling_psql_port,
                'data_modeling_app_name': self.data_modeling_app_name,
                'data_modeling_app_version': self.data_modeling_app_version,
                'data_modeling_jlab_app_name': self.data_modeling_jlab_app_name,
                'data_modeling_jlab_app_version': self.data_modeling_jlab_app_version,
                'git_user_mail': git_user_mail,
                'ingress_host': self.ingress_host,
                'superset_mcp_enabled': self.superset_mcp_enabled,
                'superset_mcp_url': self.superset_mcp_url,
                'airflow_mcp_enabled': self.airflow_mcp_enabled,
                'airflow_mcp_url': self.airflow_mcp_url,
                'airflow_mcp_token_url': self.airflow_mcp_token_url,
                'mcp_hub_enabled': self.mcp_hub_enabled,
                'mcp_hub_url': self.mcp_hub_url,
                'mcp_git_provider': self.mcp_git_provider,
                'dwh_type': self.dwh_type
            }
            # Ensure output directory exists
            output_dir = os.path.dirname(self.data_modeling_values_path)
            if not os.path.exists(output_dir):
                logger.info(f"Creating output directory: {output_dir}")
                os.makedirs(output_dir, exist_ok=True)
            self.render_template(self.data_modeling_render_template_values_path, self.data_modeling_values_path, context)
            logger.info(f"Successfully rendered Data Modeling Hub values file to {self.data_modeling_values_path}")
        except Exception as e:
            logger.error(f"Failed to render Data Modeling Hub values file: {str(e)}")
            raise

    def render_extra_values_file(self):
        """Render the extra values file from template"""
        logger.info("Rendering extra values file from template")
        try:
            context = {
                'chart_name': self.data_modeling_chart_repo_name,
                'chart_repo': self.data_modeling_chart_repo,
                'chart_version': self.data_modeling_chart_version,
                'namespace': self.namespace,
                'customer': self.customer,
                'domain_name': self.domain_name,
                'cloud_provider': self.cloud_provider,
                'dns_provider': self._dns_provider(),
                'superset_mcp_enabled': self.superset_mcp_enabled
            }
            # Ensure output directory exists
            output_dir = os.path.dirname(self.data_modeling_extra_values_path)
            if not os.path.exists(output_dir):
                logger.info(f"Creating output directory: {output_dir}")
                os.makedirs(output_dir, exist_ok=True)
            self.render_template(self.data_modeling_extra_render_template_values_path, self.data_modeling_extra_values_path, context)
            logger.info(f"Successfully rendered extra values file to {self.data_modeling_extra_values_path}")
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
        logger.info(f"Starting Platform Data Modeling deployment for customer: {self.customer}")
        try:
            # Get secrets from vault
            logger.info("Retrieving secrets from vault")
            oauth_client_id = self.get_secret_from_vault(
                secret_name="client_id",
                secret_path="/data-modeling/sso-clients-secrets/",
            )
            oauth_client_secret = self.get_secret_from_vault(
                secret_name="client_secret",
                secret_path="/data-modeling/sso-clients-secrets/",
            )
            oauth_client_secret_token = self.get_secret_from_vault(
                secret_name="secret_token",
                secret_path="/data-modeling/sso-clients-secrets/",
            )
            data_modeling_psql_username = self.get_secret_from_vault(
                secret_name="username", 
                secret_path="/data-modeling/database-secrets/",
            )
            data_modeling_psql_database = self.get_secret_from_vault(
                secret_name="database", 
                secret_path="/data-modeling/database-secrets/",
            )
            data_modeling_psql_password = self.get_secret_from_vault(
                secret_name="password", 
                secret_path="/data-modeling/database-secrets/",
            )
            oauth_callback_url = self.oauth_callback_url
            oauth_auth_url = self.oauth_auth_url
            oauth_token_url = self.oauth_token_url
            oauth_userinfo_url = self.oauth_userinfo_url
            data_modeling_psql_host = "fast2dev-global-psql.global-postgresql.svc.cluster.local"
            data_modeling_psql_port = "5432"
            data_modeling_app_name = self.data_modeling_app_name
            data_modeling_app_version = self.data_modeling_app_version
            git_user_mail = self.data_services_admin_email
            # Render extra values files
            self.render_extra_values_file()
            # Deploy extra resources
            self.deploy_extra_resources()
            # Render Data Modeling Hub values file
            self.render_data_modeling_hub_values_file(
                oauth_client_id=oauth_client_id, 
                oauth_client_secret=oauth_client_secret, 
                oauth_callback_url=oauth_callback_url, 
                oauth_auth_url=oauth_auth_url, 
                oauth_token_url=oauth_token_url, 
                oauth_userinfo_url=oauth_userinfo_url, 
                oauth_client_secret_token=oauth_client_secret_token, 
                data_modeling_psql_username=data_modeling_psql_username, 
                data_modeling_psql_database=data_modeling_psql_database, 
                data_modeling_psql_password=data_modeling_psql_password, 
                data_modeling_psql_host=data_modeling_psql_host, 
                data_modeling_psql_port=data_modeling_psql_port, 
                data_modeling_app_name=data_modeling_app_name, 
                data_modeling_app_version=data_modeling_app_version, 
                git_user_mail=git_user_mail
            )
            # Deploy Data Modeling
            logger.info("Deploying Data Modeling")
            self.deploy_service(
                chart_repo_name=self.data_modeling_chart_repo_name,
                chart_repo=self.data_modeling_chart_repo,
                deployment_name=self.data_modeling_deployment_name,
                chart_name=self.data_modeling_chart_name,
                chart_version=self.data_modeling_chart_version,
                namespace=self.namespace,
                values_path=self.data_modeling_values_path
            )
            # Wait for Data Modeling to be ready.
            logger.info("Waiting for Data Modeling to be ready...")
            self._wait_for_rollouts(self.data_modeling_deployment_name, self.namespace)
            self._wait_for_pods_ready(
                label_selector="fast2dev=data-modeling",
                namespace=self.namespace,
                timeout_seconds=300,
                poll_interval=5,
            )
            # Metadata Collection
            app_version_data_modeling = self.get_deployed_app_version(self.data_modeling_deployment_name, self.namespace)
            app_version = {
                "data_modeling": app_version_data_modeling
            }
            deployment_record = {
                "customer": self.customer,
                "customer_main_domain": self.customer_root_domain,
                "deployment_environment": self.deployment_environment,
                "deployment_name": self.data_modeling_deployment_name,
                "chart_name": self.data_modeling_chart_name,
                "chart_version": self.data_modeling_chart_version,
                "app_name": self.data_modeling_app_name,
                "app_version": app_version,
                "deploy_date": datetime.now().strftime("%Y-%m-%d")
            }
            logger.info("Adding deployment record to metadata collector")
            self.metadata_collector.add_deployment_record(deployment_record)
            logger.info("Platform Data Modeling deployment completed successfully")
            return "Platform Data Modeling deployed successfully"
        except Exception as e:
            logger.error(f"Deployment failed: {str(e)}")
            raise

    @classmethod
    def from_cli_args(cls, args):
        """Create a PlatformDataModeling instance from CLI arguments"""
        logger.info("Creating PlatformDataModeling instance from CLI arguments")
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
            namespace=args.namespace,
            code_server_image=args.code_server_image,
            jupyterlab_image=args.jupyterlab_image,
            bi_system=args.bi_system,
            airflow_mcp_enabled=args.airflow_mcp_enabled,
            mcp_hub_enabled=args.mcp_hub_enabled,
            git_provider=args.git_provider
        )

if __name__ == "__main__":
    # Configure file logging if running as main script
    log_file = "data_modeling_deployment.log"
    file_handler = logging.FileHandler(log_file)
    file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    logger.addHandler(file_handler)
    logger.info(f"Starting Platform Data Modeling deployment script, logging to {log_file}")
    parser = argparse.ArgumentParser(
        description="Platform Data Modeling Deployment Tool",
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
        help='Chart version for Data Modeling'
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
        default='data-modeling',
        help='Kubernetes namespace for deployment (default: data-modeling)'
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
    optional_args.add_argument(
        '--code_server_image',
        default=None,
        help='Full image ref (registry/repo:tag) for the VS Code flavour.'
    )
    optional_args.add_argument(
        '--jupyterlab_image',
        default=None,
        help='Full image ref (registry/repo:tag) for the JupyterLab flavour.'
    )
    optional_args.add_argument(
        '--bi_system',
        default=None,
        help='BI system deployed on the platform; superset enables the Superset MCP in IDE workspaces.'
    )
    optional_args.add_argument(
        '--airflow_mcp_enabled',
        action='store_true',
        help='Data Orchestration (Airflow) is deployed; wires the per-user Airflow MCP into IDE workspaces.'
    )
    optional_args.add_argument(
        '--mcp_hub_enabled',
        action='store_true',
        help='The data-mcp-hub is deployed; IDE workspaces get one hub MCP entry instead of per-service entries.'
    )
    optional_args.add_argument(
        '--git_provider',
        default=None,
        help='Git provider of the data repositories (github/gitlab/gitea/bitbucket); selects the git MCP entry in IDE workspaces.'
    )
    # Parse arguments
    parser.add_argument('--environment', choices=ENVIRONMENTS, default=None, help='Platform environment used for sizing (production or development)')
    args = parser.parse_args()
    # Set debug level if requested
    if args.debug:
        logger.setLevel(logging.DEBUG)
        logger.debug("Debug logging enabled")
    try:
        logger.info(f"Deploying Platform Data Modeling for customer: {args.customer}")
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
        logger.info("Creating PlatformDataModeling instance")
        manager = PlatformDataModeling.from_cli_args(args)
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
        logger.info("Platform Data Modeling deployment script completed")

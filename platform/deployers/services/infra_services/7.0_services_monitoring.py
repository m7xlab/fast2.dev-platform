import hashlib
import subprocess
import os
from datetime import datetime
import base64
import json
import requests
import logging
import sys
import argparse
from pathlib import Path
from jinja2 import Environment, FileSystemLoader, TemplateNotFound, select_autoescape # type: ignore
from cli.state import vault_structure_path
from utils.helm_utils import add_or_keep_helm_repo
from utils.readiness import wait_until
from utils.environment_profiles import ENVIRONMENTS, resolve_environment, service_size

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger('services_monitoring_deployer')

class PlatformMonitoring:
    def __init__(self, chart_version, customer, metadata_collector, cloud_provider, domain_name,
                 project_id=None, cluster_name=None, kube_config_path=None, namespace="monitoring", dry_run=False, platform_environment=None,
                 user_email=None, platform_features=None,
                 # Drives the chart's local-CA volume mount and OAuth TLS
                 # client paths (see services_monitoring/template_values.yaml
                 # around lines 535 and 794). Previously the chart used
                 # ``cloud_provider == "self-managed"`` as a proxy, which
                 # forced local-CA mounting even when the user picked a
                 # real cert provider. The CLI passes this from
                 # ``state.config['secrets_cert_provider']``.
                 cert_provider=None):
        self.deployment_environment = "infrastructure"
        self.namespace = namespace
        self.user_email = user_email
        self.platform_features = {'cloud_provider': cloud_provider, **(platform_features or {})}
        self.customer = customer
        self.domain_name = domain_name
        self.cloud_provider = cloud_provider
        self.metadata_collector = metadata_collector
        self.dry_run = dry_run
        self.platform_environment = resolve_environment(platform_environment, cloud_provider)
        self.size = service_size("services_monitoring", self.platform_environment)
        # See kwarg docstring. Fallback only kicks in when the deployer
        # is invoked directly (dev_test_*) without going through the
        # CLI; the CLI passes the wizard-collected value explicitly.
        self.cert_provider = cert_provider or "selfsigned"
        if not cert_provider:
            logger.warning(
                "ServicesMonitoring: no cert_provider supplied; "
                "defaulting to 'selfsigned'. Pass --cert-provider "
                "<slug> (CLI) to override."
            )
        #For local development

        self.secret_file = str(vault_structure_path(customer))
        if not os.path.exists(self.secret_file):
            raise FileNotFoundError(f"Secret file not found: {self.secret_file}")

        # Service specific
        self.chart_version = chart_version
        self.deployment_name = "monitoring"
        self.chart_repo_name = "grafana-community"
        self.chart_name = "grafana-community/grafana"
        self.chart_repo = "https://grafana-community.github.io/helm-charts"
        self.values_path = "charts/infra_services_charts/services_monitoring/values.yaml"
        self.render_template_values_path = "charts/infra_services_charts/services_monitoring/template_values.yaml"
        self.dashboards_dir = "charts/infra_services_charts/services_monitoring/dashboards"
        self.alert_render_template_values_path = "charts/infra_services_charts/services_monitoring/template_alerts_cm.yaml"
        self.alert_values_path = "charts/infra_services_charts/services_monitoring/alerts_cm.yaml"
        self.customer_root_domain = f"{self.customer}.{self.domain_name}"
        self.ingress_host = f"monitoring.{self.customer_root_domain}"
        self.oauth_auth_url = f"https://login.{self.customer_root_domain}/realms/{self.customer}/protocol/openid-connect/auth"
        self.oauth_token_url = f"https://login.{self.customer_root_domain}/realms/{self.customer}/protocol/openid-connect/token"
        self.oauth_api_url = f"https://login.{self.customer_root_domain}/realms/{self.customer}/protocol/openid-connect/userinfo"
        self.oauth_signout_redirect_url = f"https://login.{self.customer_root_domain}/realms/{self.customer}/protocol/openid-connect/logout?post_logout_redirect_uri=https%3A%2F%2F{self.customer_root_domain}%2Flogin"
        self.monitoring_agent_email = f"no-reply@{self.customer_root_domain}"
        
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
                self.monitoring_k8s_sa = f"monitoring-k8s-sa@{self.project_id}.iam.gserviceaccount.com"
                logger.info(f"Configured for GCP with project ID: {self.project_id}")
            elif self.cloud_provider == "aws":  # Leave for future clouds. Not supported yet
                self.project_id = None
                self.monitoring_k8s_sa = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                logger.info(f"Configured for AWS with cluster: {self.cluster_name}")
            elif self.cloud_provider == "azure":  # Leave for future clouds. Not supported yet
                self.project_id = None
                self.monitoring_k8s_sa = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                logger.info(f"Configured for Azure with cluster: {self.cluster_name}")
            elif self.cloud_provider == "self-managed":
                self.project_id = None
                self.monitoring_k8s_sa = None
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
            self.alert_render_template_values_path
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

    def deploy_config_maps(self):
        """Deploy ConfigMaps for dashboards and alerts"""
        logger.info("Deploying ConfigMaps")
        try:
            # Create namespace if it doesn't exist
            kubectl_ns_command = f"kubectl create namespace {self.namespace} --save-config --dry-run=client -o=yaml | kubectl --kubeconfig={self.kube_config} apply -f -"
            self.execute_kubectl(kubectl_ns_command)
            
            self.filter_alert_rules()
            kubectl_command = [
                "kubectl", "apply", "-f",
                self.alert_values_path,
                "--namespace", self.namespace,
                "--kubeconfig", self.kube_config
            ]
            self.execute_command(kubectl_command)
            self.deploy_dashboards()
            logger.info("Successfully deployed ConfigMaps")
        except Exception as e:
            logger.error(f"Failed to deploy ConfigMaps: {str(e)}")
            raise

    def execute_kubectl(self, command):
        """Execute a kubectl command with proper error handling"""
        # Dry-run mode: show command without executing
        if self.dry_run:
            logger.info(f"[DRY-RUN] Would execute: {command}")
            print(f"[DRY-RUN] Would execute: {command}")
            return ""  # Return mock success
        
        logger.debug(f"Executing kubectl command: {command}")
        try:
            result = subprocess.run(command, shell=True, check=True, capture_output=True, text=True)
            logger.debug(f"Command output: {result.stdout}")
            return result.stdout
        except subprocess.CalledProcessError as e:
            logger.error(f"Kubectl command failed: {command}")
            logger.error(f"Status code: {e.returncode}")
            logger.error(f"Output: {e.stdout}")
            logger.error(f"Error: {e.stderr}")
            raise Exception(f"Kubectl execution failed: {e.stderr}")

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

    CONTROL_PLANE_NAMESPACE = "data-control-plane"
    CONTROL_PLANE_GRAFANA_SECRET = "fast2dev-control-plane-grafana"
    CONTROL_PLANE_SERVICE_ACCOUNT = "fast2dev-control-plane"

    def _kubectl_quiet(self, args, input_text=None):
        """Run kubectl without logging its output (used for secrets)."""
        cmd = ["kubectl"] + ([f"--kubeconfig={self.kube_config}"] if getattr(self, "kube_config", None) else []) + args
        return subprocess.run(cmd, input=input_text, capture_output=True, text=True)

    GRAFANA_READY_TIMEOUT_S = 600

    @staticmethod
    def _grafana_health(base):
        try:
            status = requests.get(f"{base}/api/health", timeout=10).status_code
        except requests.RequestException as exc:
            return False, type(exc).__name__
        return status == 200, f"HTTP {status}"

    def ensure_control_plane_grafana_token(self):
        """Give the control plane a read-only Grafana token for the landing page alert tile.

        Creates a Viewer service account in Grafana, issues a token and stores it in the
        control-plane namespace as a Secret. An existing token that still works is kept.
        """
        if self.dry_run:
            logger.info("[DRY-RUN] Would ensure the control-plane Grafana token")
            return
        res = self._kubectl_quiet(["get", "secret", "root-secrets-monitoring", "-n", self.namespace, "-o", "json"])
        if res.returncode != 0:
            logger.warning("Grafana admin secret not found; skipping control-plane Grafana token")
            return
        data = json.loads(res.stdout).get("data", {})
        admin = (base64.b64decode(data.get("adminUser", "")).decode(), base64.b64decode(data.get("adminPassword", "")).decode())
        base = f"https://{self.ingress_host}"
        wait_until(lambda: self._grafana_health(base), self.GRAFANA_READY_TIMEOUT_S, "Grafana API", logger.info)

        current = self._kubectl_quiet(["get", "secret", self.CONTROL_PLANE_GRAFANA_SECRET, "-n", self.CONTROL_PLANE_NAMESPACE,
                                       "-o", "jsonpath={.data.GRAFANA_API_TOKEN}"])
        if current.returncode == 0 and current.stdout:
            token = base64.b64decode(current.stdout).decode()
            if requests.get(f"{base}/api/user", headers={"Authorization": f"Bearer {token}"}, timeout=15).status_code == 200:
                logger.info("Control-plane Grafana token is valid; keeping it")
                return

        found = requests.get(f"{base}/api/serviceaccounts/search", params={"query": self.CONTROL_PLANE_SERVICE_ACCOUNT},
                             auth=admin, timeout=15)
        found.raise_for_status()
        accounts = [a for a in found.json().get("serviceAccounts", []) if a.get("name") == self.CONTROL_PLANE_SERVICE_ACCOUNT]
        if accounts:
            sa_id = accounts[0]["id"]
        else:
            created = requests.post(f"{base}/api/serviceaccounts", auth=admin, timeout=15,
                                    json={"name": self.CONTROL_PLANE_SERVICE_ACCOUNT, "role": "Viewer", "isDisabled": False})
            created.raise_for_status()
            sa_id = created.json()["id"]
        issued = requests.post(f"{base}/api/serviceaccounts/{sa_id}/tokens", auth=admin, timeout=15,
                               json={"name": f"control-plane-{datetime.now().strftime('%Y%m%d%H%M%S')}"})
        issued.raise_for_status()
        manifest = {
            "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": self.CONTROL_PLANE_GRAFANA_SECRET, "namespace": self.CONTROL_PLANE_NAMESPACE},
            "stringData": {"GRAFANA_API_TOKEN": issued.json()["key"]},
        }
        self._kubectl_quiet(["create", "namespace", self.CONTROL_PLANE_NAMESPACE])
        applied = self._kubectl_quiet(["apply", "-f", "-"], input_text=json.dumps(manifest))
        if applied.returncode != 0:
            raise Exception("Could not store the control-plane Grafana token")
        logger.info("Stored a new control-plane Grafana token")

    def alerts_checksum(self):
        """Checksum of the alerts ConfigMap as applied.

        Grafana reads provisioned alert rules only when it starts, so the checksum
        goes into the pod annotations: a changed rule set rolls Grafana on upgrade.
        """
        with open(self.alert_values_path, 'rb') as f:
            return hashlib.sha256(f.read()).hexdigest()

    def render_values_file(self, oauth_client_id, oauth_client_secret, alerts_checksum=""):
        """Render the values file from template"""
        logger.info("Rendering values file from template")
        try:
            context = {
                'chart_name': self.chart_name,
                'chart_repo': self.chart_repo,
                'chart_version': self.chart_version,
                'customer': self.customer,
                'ingress_host': self.ingress_host,
                'cloud_provider': self.cloud_provider,
                'cert_provider': self.cert_provider,
                'monitoring_k8s_sa': self.monitoring_k8s_sa,
                'oauth_client_id': oauth_client_id,
                'oauth_client_secret': oauth_client_secret,
                'oauth_auth_url': self.oauth_auth_url,
                'oauth_token_url': self.oauth_token_url,
                'oauth_api_url': self.oauth_api_url,
                'oauth_signout_redirect_url': f"{self.oauth_signout_redirect_url}&client_id={oauth_client_id}",
                'monitoring_agent_email': self.monitoring_agent_email,
                'alert_email': self.user_email or self.monitoring_agent_email,
                'alerts_checksum': alerts_checksum,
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

    LEGACY_DASHBOARD_CONFIGMAPS = [
        "grafana-dashboards-bi-platform", "grafana-dashboards-k8s-microservices", "grafana-dashboards-k8s-nodes",
        "grafana-dashboards-k8s-cluster", "grafana-dashboards-k8s-storage", "bi-gcp-infra-overview", "bi-platform-alerts",
    ]

    def feature_enabled(self, requires):
        """True when every key of ``requires`` matches the deployment's features.

        Values may be a scalar or a list of allowed values. Unknown features
        (not passed by the CLI) are treated as enabled so nothing is hidden by
        accident on direct deployer runs.
        """
        for key, wanted in (requires or {}).items():
            actual = self.platform_features.get(key)
            if actual is None:
                continue
            allowed = wanted if isinstance(wanted, list) else [wanted]
            if actual not in allowed:
                return False
        return True

    @staticmethod
    def _parse_requires(text):
        """``streaming=true,bi=superset`` -> {"streaming": True, "bi": "superset"}."""
        out = {}
        for part in filter(None, (text or "").split(",")):
            key, _, value = part.partition("=")
            out[key.strip()] = {"true": True, "false": False}.get(value.strip(), value.strip())
        return out

    def filter_dashboard(self, dashboard):
        """Drop panels whose ``fast2dev_requires`` does not match (Grafana compacts the grid)."""
        kept = []
        for panel in dashboard.get("panels", []):
            requires = panel.pop("fast2dev_requires", None)
            if requires and not self.feature_enabled(requires):
                continue
            kept.append(panel)
        dashboard["panels"] = kept
        return dashboard

    def filter_alert_rules(self):
        """Remove alert rules whose ``requires`` label does not match this deployment.

        Removed rules are added to ``deleteRules`` so a feature switched off later
        also loses its alerts in Grafana.
        """
        import yaml
        with open(self.alert_values_path) as f:
            configmap = yaml.safe_load(f)
        for key, text in configmap.get("data", {}).items():
            doc = yaml.safe_load(text)
            deletes = {d["uid"] for d in doc.get("deleteRules") or []}
            for group in doc.get("groups", []):
                kept = []
                for rule in group.get("rules", []):
                    if self.feature_enabled(self._parse_requires(rule.get("labels", {}).get("requires"))):
                        kept.append(rule)
                    else:
                        deletes.add(rule["uid"])
                        logger.info(f"Skipping alert rule {rule['uid']}: not part of this deployment")
                group["rules"] = kept
            doc["groups"] = [g for g in doc.get("groups", []) if g["rules"]]
            doc["deleteRules"] = [{"orgId": 1, "uid": uid} for uid in sorted(deletes)]
            configmap["data"][key] = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=1000)
        with open(self.alert_values_path, "w") as f:
            yaml.safe_dump(configmap, f, sort_keys=False, allow_unicode=True, width=1000)

    def build_dashboard_configmaps(self):
        """One ConfigMap per dashboard JSON under dashboards/<folder>/, loaded by the Grafana sidecar.

        dashboards/folders.yaml maps each folder directory to its Grafana folder title.
        Folders listed with a ``cloud_provider`` are only deployed on that provider.
        """
        import yaml
        root = Path(self.dashboards_dir)
        folders_file = root / "folders.yaml"
        if not folders_file.exists():
            return []
        folders = yaml.safe_load(folders_file.read_text()) or {}
        requirements_file = root / "requirements.yaml"
        requirements = yaml.safe_load(requirements_file.read_text()) if requirements_file.exists() else {}
        manifests = []
        for folder_dir, meta in folders.items():
            if meta.get("cloud_provider") and meta["cloud_provider"] != self.cloud_provider:
                continue
            if not self.feature_enabled(meta.get("requires")):
                logger.info(f"Skipping dashboard folder {folder_dir}: not part of this deployment")
                continue
            for dashboard in sorted((root / folder_dir).glob("*.json")):
                data = json.loads(dashboard.read_text())
                uid = data.get("uid") or dashboard.stem
                if not self.feature_enabled((requirements or {}).get(uid)):
                    logger.info(f"Skipping dashboard {uid}: not part of this deployment")
                    continue
                manifests.append({
                    "apiVersion": "v1",
                    "kind": "ConfigMap",
                    "metadata": {
                        "name": f"grafana-dashboard-{uid}".lower()[:63],
                        "namespace": self.namespace,
                        "labels": {"grafana_dashboard": "1", "app.kubernetes.io/part-of": "fast2dev-observability"},
                        "annotations": {"grafana_folder": meta["title"]},
                    },
                    "data": {dashboard.name: json.dumps(self.filter_dashboard(data), indent=2)},
                })
        return manifests

    def deploy_dashboards(self):
        """Apply repo dashboards, prune removed ones and drop the legacy dashboard ConfigMaps."""
        manifests = self.build_dashboard_configmaps()
        self.execute_command(["kubectl", "delete", "configmap", *self.LEGACY_DASHBOARD_CONFIGMAPS,
                              "-n", self.namespace, "--ignore-not-found", "--kubeconfig", self.kube_config])
        wanted = {m["metadata"]["name"] for m in manifests}
        existing = self.execute_command(["kubectl", "get", "configmap", "-n", self.namespace,
                                         "-l", "app.kubernetes.io/part-of=fast2dev-observability,grafana_dashboard=1",
                                         "-o", "jsonpath={.items[*].metadata.name}", "--kubeconfig", self.kube_config])
        stale = [name for name in (existing or "").split() if name not in wanted]
        if stale:
            self.execute_command(["kubectl", "delete", "configmap", *stale, "-n", self.namespace,
                                  "--kubeconfig", self.kube_config])
        if not manifests:
            return
        manifest_path = f"/tmp/{self.customer}-grafana-dashboards.json"
        with open(manifest_path, "w") as f:
            json.dump({"apiVersion": "v1", "kind": "List", "items": manifests}, f)
        self.execute_command(["kubectl", "apply", "--server-side", "--force-conflicts", "-f", manifest_path,
                              "--kubeconfig", self.kube_config])
        os.remove(manifest_path)
        logger.info(f"Deployed {len(manifests)} dashboards, pruned {len(stale)}")

    def render_cm_files(self):
        """Render ConfigMap files from templates"""
        logger.info("Rendering ConfigMap files")
        try:
            context = {
                'project_id': self.project_id
            }
            
            # Ensure output directories exist
            for path in [self.alert_values_path]:
                output_dir = os.path.dirname(path)
                if not os.path.exists(output_dir):
                    logger.info(f"Creating output directory: {output_dir}")
                    os.makedirs(output_dir, exist_ok=True)
            
            self.render_template(self.alert_render_template_values_path, self.alert_values_path, context)
            logger.info("Successfully rendered ConfigMap files")
        except Exception as e:
            logger.error(f"Failed to render ConfigMap files: {str(e)}")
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
        logger.info(f"Getting secret {secret_name} from local vault")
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
        logger.info(f"Starting Platform Monitoring deployment for customer: {self.customer}")
        try:
            # Get secrets from vault
            # Get OAuth secrets
            oauth_client_id = self.get_secret_from_vault(
                secret_name="CLIENT_ID", 
                secret_path="/data-platform-monitoring/sso-clients-secrets/",
            )
            oauth_client_secret = self.get_secret_from_vault(
                secret_name="CLIENT_SECRET", 
                secret_path="/data-platform-monitoring/sso-clients-secrets/",
            )
            
            self.render_cm_files()
            self.deploy_config_maps()

            self.render_values_file(
                oauth_client_id=oauth_client_id,
                oauth_client_secret=oauth_client_secret,
                alerts_checksum=self.alerts_checksum(),
            )
            
            # Deploy service
            logger.info("Deploying monitoring service")
            self.deploy_service(
                chart_repo_name=self.chart_repo_name,
                chart_repo=self.chart_repo,
                deployment_name=self.deployment_name,
                chart_name=self.chart_name,
                chart_version=self.chart_version,
                namespace=self.namespace,
                values_path=self.values_path
            )
            
            try:
                self.ensure_control_plane_grafana_token()
            except Exception as exc:
                logger.warning(f"Control-plane Grafana token not set: {exc}")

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
            logger.info("Platform Monitoring deployment completed successfully")
            return "Platform Monitoring deployed successfully"
            
        except Exception as e:
            logger.error(f"Deployment failed: {str(e)}")
            raise

    @classmethod
    def from_cli_args(cls, args):
        """Create a PlatformMonitoring instance from CLI arguments"""
        logger.info("Creating PlatformMonitoring instance from CLI arguments")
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
            user_email=getattr(args, 'user_email', None),
            platform_features=getattr(args, 'platform_features', None),
            namespace=args.namespace
        )

if __name__ == "__main__":
    # Configure file logging if running as main script
    log_file = "services_monitoring_deployment.log"
    file_handler = logging.FileHandler(log_file)
    file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    logger.addHandler(file_handler)
    logger.info(f"Starting Platform Monitoring deployment script, logging to {log_file}")
    
    parser = argparse.ArgumentParser(
        description="Platform Monitoring Deployment Tool",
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
        help='Chart version for Grafana'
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
        default='monitoring',
        help='Kubernetes namespace for deployment (default: monitoring)'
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
        logger.info(f"Deploying Platform Monitoring for customer: {args.customer}")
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
        logger.info("Creating PlatformMonitoring instance")
        manager = PlatformMonitoring.from_cli_args(args)
        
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
        logger.info("Platform Monitoring deployment script completed")

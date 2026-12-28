"""MCP hub deployer: one Keycloak-protected MCP endpoint for the whole platform.

Installs the local chart ``charts/data_services_charts/data_mcp_hub/hub`` (agentgateway)
in the ``data-mcp-hub`` namespace and federates the MCP servers of every platform
service that is deployed in the cluster:

* control plane, Superset, Airflow, DataHub and Grafana run under the caller's own
  Keycloak identity (the hub passes the validated user token through);
* Airbyte verifies the same token, Argo Workflows and Kubernetes use dedicated
  service accounts and are limited by realm role at the hub.

Backends are detected from the cluster, so the hub only exposes what exists.
"""
import argparse
import json
import logging
import os
import subprocess
import sys
from datetime import datetime

from jinja2 import Environment, FileSystemLoader, TemplateNotFound, select_autoescape  # type: ignore

from utils.helm_utils import wait_for_pods_ready
from utils.environment_profiles import ENVIRONMENTS, resolve_environment, service_size

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger('data_mcp_hub_deployer')

HUB_CLIENT_ID = "data-mcp-hub-fast2dev-data-platform"
BACKEND_REQUEST_TIMEOUT = "300s"
ROLES_ADMIN = ["Admin", "consoleAdmin"]
ROLES_USER = ROLES_ADMIN + ["User"]
ROLES_ANY = ROLES_USER + ["Viewer"]
ADMIN_ONLY_TOOLS = {
    "airbyte": [
        "permanently_delete_cloud_source",
        "permanently_delete_cloud_destination",
        "permanently_delete_cloud_connection",
        "permanently_delete_custom_source_definition",
    ],
    "argo": ["stop_workflow", "terminate_workflow"],
}


class PlatformMcpHub:
    def __init__(self, chart_version, customer, metadata_collector, cloud_provider, domain_name,
                 project_id=None, cluster_name=None, kube_config_path=None,
                 app_version=None, grafana_mcp_version="2.10.0", kubernetes_mcp_version="v0.2.0",
                 airbyte_mcp_version=None, airbyte_workspace_id=None, airbyte_safe_mode="1",
                 backends=None, size=None, namespace="data-mcp-hub", dry_run=False,
                 platform_environment=None, bi_enabled=True, **_extra):
        self.deployment_environment = "data-services"
        self.cloud_provider = cloud_provider
        self.domain_name = domain_name
        self.namespace = namespace
        self.customer = customer
        self.metadata_collector = metadata_collector
        self.dry_run = dry_run

        self.project_id = project_id
        self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
        self.kube_config = kube_config_path if kube_config_path else f'/tmp/{self.cluster_name}-kubeconfig.yaml'
        if not os.path.exists(self.kube_config):
            logger.warning(f"Kubeconfig file not found at {self.kube_config}. Deployment may fail.")

        self.customer_root_domain = f"{self.customer}.{self.domain_name}"
        self.ingress_host = f"data-mcp-hub.{self.customer_root_domain}"
        self.keycloak_issuer = f"https://login.{self.customer_root_domain}/realms/{self.customer}"

        self.chart_version = chart_version
        self.app_version = app_version or "1.8.1"
        self.gateway_version = self.app_version if self.app_version.startswith("v") else f"v{self.app_version}"
        self.grafana_mcp_version = grafana_mcp_version
        self.kubernetes_mcp_version = kubernetes_mcp_version
        self.airbyte_mcp_version = airbyte_mcp_version
        self.airbyte_workspace_id = airbyte_workspace_id or ""
        self.airbyte_safe_mode = str(airbyte_safe_mode)
        self.requested_backends = [b.strip() for b in backends.split(",")] if isinstance(backends, str) and backends else backends
        self.bi_enabled = bool(bi_enabled)
        self.platform_environment = resolve_environment(platform_environment, cloud_provider)
        self.size = {**service_size("data_mcp_hub", self.platform_environment), **(size or {})}

        self.deployment_name = "data-mcp-hub"
        self.chart_name = "data-mcp-hub"
        self.app_name = "agentgateway"
        base = "charts/data_services_charts/data_mcp_hub"
        self.chart_path = f"{base}/hub"
        self.values_template = f"{base}/template_values.yaml"
        self.values_path = f"{base}/values.yaml"
        for path in (self.values_template, self.chart_path):
            if not os.path.exists(path):
                raise FileNotFoundError(f"Required path not found: {path}")

        self.argo_namespace = "data-cicd-workflows"
        self.backend_catalog = {
            "controlplane": {
                "namespace": "data-control-plane", "selector": "app.kubernetes.io/name=control-plane",
                "fresh_service": f"fast2dev-{customer}-control-plane",
                "port": 80, "path": "/mcp", "auth": "passthrough",
            },
            "superset": {
                "namespace": "data-analysis", "service": "data-analysis-hub-mcp",
                "port": 5008, "path": "/mcp", "auth": "passthrough",
            },
            "airflow": {
                "namespace": "data-orchestration", "service": "data-orchestration-api-server",
                "port": 8080, "path": "/mcp/v1/", "auth": "passthrough",
            },
            "datahub": {
                "namespace": "data-governance", "service": "data-governance-datahub-mcp",
                "port": 8000, "path": "/mcp", "auth": "passthrough",
            },
            "grafana": {
                "namespace": "monitoring", "service": "monitoring-grafana", "local": True,
                "port": 8000, "path": "/mcp", "auth": "passthrough",
            },
            "airbyte": {
                "namespace": "data-replication", "service": "data-replication-airbyte-server-svc", "local": True,
                "port": 8080, "path": "/mcp", "auth": "passthrough", "role": "user",
            },
            "argo": {
                "namespace": self.argo_namespace, "service": "data-platform-argo-workflows-server",
                "port": 2746, "kind": "openapi", "auth": "serviceaccount", "role": "user",
            },
            "kubernetes": {
                "always": True, "local": True,
                "port": 8080, "path": "/mcp", "auth": "none", "role": "admin",
            },
        }

    def execute_command(self, command):
        cmd_str = ' '.join(command)
        if self.dry_run:
            logger.info(f"[DRY-RUN] Would execute: {cmd_str}")
            print(f"[DRY-RUN] Would execute: {cmd_str}")
            return ""
        logger.debug(f"Executing command: {cmd_str}")
        try:
            result = subprocess.run(command, check=True, capture_output=True, text=True)
            return result.stdout
        except subprocess.CalledProcessError as e:
            logger.error(f"Command failed: {cmd_str}")
            logger.error(f"Output: {e.stdout}")
            logger.error(f"Error: {e.stderr}")
            raise Exception(f"Execution failed for command {cmd_str}: {e.stderr}")

    def render_template(self, template_path, output_path, context):
        try:
            env = Environment(autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False), loader=FileSystemLoader(os.path.dirname(template_path)))
            output = env.get_template(os.path.basename(template_path)).render(context)
            with open(output_path, 'w') as f:
                f.write(output)
        except TemplateNotFound:
            raise FileNotFoundError(f"Template not found: {template_path}")

    def _find_service(self, spec):
        """Name of the backing Service in the cluster, or None when the service is not deployed.

        In dry-run there is no cluster: every backend is assumed to be installed fresh.
        """
        if self.dry_run:
            return spec.get("service") or spec.get("fresh_service")
        command = ["kubectl", "get", "svc", "-n", spec["namespace"], "--kubeconfig", self.kube_config,
                   "-o", "jsonpath={.items[*].metadata.name}"]
        if spec.get("selector"):
            command += ["-l", spec["selector"]]
        try:
            result = subprocess.run(command, check=False, capture_output=True, text=True)
        except OSError as e:
            logger.warning(f"kubectl not available while detecting backends: {e}")
            return None
        if result.returncode != 0:
            return None
        names = result.stdout.split()
        if spec.get("service"):
            return spec["service"] if spec["service"] in names else None
        port_names = [n for n in names if "valkey" not in n and "redis" not in n]
        return port_names[0] if port_names else None

    def detect_backends(self):
        """Resolve every backend of the catalog to a hub target, skipping services that are not deployed."""
        targets = []
        for name, spec in self.backend_catalog.items():
            if self.requested_backends is not None and name not in self.requested_backends:
                continue
            if name == "superset" and not self.bi_enabled:
                logger.info("No BI tool is installed; leaving 'superset' out of the hub.")
                continue
            service = None
            if not spec.get("always"):
                service = self._find_service(spec)
                if not service:
                    logger.info(f"Backend '{name}' is not deployed; leaving it out of the hub.")
                    continue
            if spec.get("local"):
                host = f"{self.deployment_name}-{name}.{self.namespace}.svc.cluster.local"
            else:
                host = f"{service}.{spec['namespace']}.svc.cluster.local"
            target = {"name": name, "kind": spec.get("kind", "mcp"), "auth": spec["auth"], "role": spec.get("role", "any")}
            if target["kind"] == "openapi":
                target["host"] = f"{host}:{spec['port']}"
                target["schema_file"] = f"/config/{name}-openapi.json"
            else:
                target["url"] = f"http://{host}:{spec['port']}{spec['path']}"
            targets.append(target)
            logger.info(f"Backend '{name}' added to the hub.")
        if not targets:
            raise RuntimeError("No MCP backends detected; deploy at least one platform service before the hub.")
        return targets

    def authorization_server_metadata(self):
        oidc = f"{self.keycloak_issuer}/protocol/openid-connect"
        resource = f"https://{self.ingress_host}/mcp"
        return json.dumps({
            "issuer": resource,
            "authorization_endpoint": f"{oidc}/auth",
            "token_endpoint": f"{oidc}/token",
            "jwks_uri": f"{oidc}/certs",
            "revocation_endpoint": f"{oidc}/revoke",
            "registration_endpoint":
                f"https://{self.ingress_host}/.well-known/oauth-authorization-server/mcp/client-registration",
            "response_types_supported": ["code"],
            "response_modes_supported": ["query"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
            "scopes_supported": ["openid", "profile", "email", "offline_access"],
        })

    def render_values(self, targets):
        names = {t["name"] for t in targets}
        if "airbyte" in names and not self.airbyte_mcp_version:
            raise ValueError("airbyte_mcp_version is not set (13.0_data_mcp_hub in data_services_config.json)")
        self.render_template(self.values_template, self.values_path, {
            'deployment_name': self.deployment_name,
            'gateway_version': self.gateway_version,
            'ingress_host': self.ingress_host,
            'keycloak_issuer': self.keycloak_issuer,
            'hub_client_id': HUB_CLIENT_ID,
            'authorization_server_metadata': self.authorization_server_metadata(),
            'targets': targets,
            'backend_request_timeout': BACKEND_REQUEST_TIMEOUT,
            'roles_any': ROLES_ANY,
            'roles_user': ROLES_USER,
            'roles_admin': ROLES_ADMIN,
            'restricted_admin_targets': [t["name"] for t in targets if t["role"] == "admin"],
            'restricted_user_targets': [t["name"] for t in targets if t["role"] == "user"],
            'admin_only_tools': [f"{name}/{tool}" for name in sorted(names) for tool in ADMIN_ONLY_TOOLS.get(name, [])],
            'argo_enabled': str("argo" in names),
            'argo_namespace': self.argo_namespace,
            'grafana_enabled': str("grafana" in names),
            'grafana_mcp_version': self.grafana_mcp_version,
            'grafana_url': "http://monitoring-grafana.monitoring.svc.cluster.local",
            'kubernetes_enabled': str("kubernetes" in names),
            'kubernetes_mcp_version': self.kubernetes_mcp_version,
            'airbyte_enabled': str("airbyte" in names),
            'airbyte_mcp_version': self.airbyte_mcp_version,
            'airbyte_api_url': "http://data-replication-airbyte-server-svc.data-replication.svc.cluster.local:8001/api/public/v1",
            'airbyte_workspace_id': self.airbyte_workspace_id,
            'airbyte_safe_mode': self.airbyte_safe_mode,
            'size': self.size,
        })

    def helm_install(self, release, chart, values_path):
        self.execute_command([
            "helm", "upgrade", "-i", release, chart,
            "--namespace", self.namespace, "--create-namespace",
            "--wait", "--timeout", "15m",
            "--values", values_path,
            "--kubeconfig", self.kube_config,
        ])
        logger.info(f"Successfully deployed {release} in namespace {self.namespace}")

    def run(self):
        logger.info(f"Starting MCP hub deployment for customer: {self.customer}")
        try:
            targets = self.detect_backends()
            self.render_values(targets)
            self.helm_install(self.deployment_name, self.chart_path, self.values_path)

            if not self.dry_run:
                wait_for_pods_ready(
                    label_selector=f"app.kubernetes.io/instance={self.deployment_name}",
                    namespace=self.namespace,
                    kubeconfig=self.kube_config,
                    timeout_seconds=600,
                )

            self.metadata_collector.add_deployment_record({
                "customer": self.customer,
                "customer_main_domain": self.customer_root_domain,
                "deployment_environment": self.deployment_environment,
                "deployment_name": self.deployment_name,
                "chart_name": self.chart_name,
                "chart_version": self.chart_version,
                "app_name": self.app_name,
                "app_version": self.app_version,
                "deploy_date": datetime.now().strftime("%Y-%m-%d"),
            })
            logger.info(f"MCP hub available at https://{self.ingress_host}/mcp with backends: "
                        f"{', '.join(t['name'] for t in targets)}")
            return "MCP hub deployed successfully"
        except Exception as e:
            logger.error(f"Deployment failed: {str(e)}")
            raise

    @classmethod
    def from_cli_args(cls, args):
        return cls(
            chart_version=args.chart_version,
            customer=args.customer,
            metadata_collector=args.metadata_collector,
            cloud_provider=args.cloud_provider,
            domain_name=args.domain_name,
            project_id=getattr(args, 'project_id', None),
            cluster_name=args.cluster_name,
            kube_config_path=args.kube_config_path,
            platform_environment=getattr(args, 'environment', None),
            app_version=getattr(args, 'app_version', None),
            grafana_mcp_version=getattr(args, 'grafana_mcp_version', None) or "2.10.0",
            kubernetes_mcp_version=getattr(args, 'kubernetes_mcp_version', None) or "v0.2.0",
            airbyte_mcp_version=getattr(args, 'airbyte_mcp_version', None),
            airbyte_workspace_id=getattr(args, 'airbyte_workspace_id', None),
            backends=getattr(args, 'backends', None),
            namespace=getattr(args, 'namespace', None) or "data-mcp-hub",
            dry_run=getattr(args, 'dry_run', False),
        )


def main():
    parser = argparse.ArgumentParser(description="Deploy the Fast2.Dev MCP hub (agentgateway)")
    parser.add_argument('--customer', required=True)
    parser.add_argument('--chart_version', default='1.0.0')
    parser.add_argument('--app_version', default='1.7.0')
    parser.add_argument('--cloud_provider', required=True, choices=['gcp', 'aws', 'azure', 'self-managed'])
    parser.add_argument('--domain_name', required=True)
    parser.add_argument('--project_id')
    parser.add_argument('--cluster_name')
    parser.add_argument('--kube_config_path')
    parser.add_argument('--grafana_mcp_version')
    parser.add_argument('--kubernetes_mcp_version')
    parser.add_argument('--airbyte_mcp_version')
    parser.add_argument('--airbyte_workspace_id')
    parser.add_argument('--backends', help='Comma separated subset of backends to expose; default is every deployed one')
    parser.add_argument('--namespace', default='data-mcp-hub')
    parser.add_argument('--dry_run', action='store_true')
    parser.add_argument('--environment', choices=ENVIRONMENTS, default=None, help='Platform environment used for sizing (production or development)')
    args = parser.parse_args()

    class _NoMetadata:
        def add_deployment_record(self, record):
            pass

    args.metadata_collector = _NoMetadata()
    try:
        print(PlatformMcpHub.from_cli_args(args).run())
    except Exception as e:
        logger.error(f"Deployment failed: {str(e)}")
        sys.exit(1)


if __name__ == "__main__":
    main()

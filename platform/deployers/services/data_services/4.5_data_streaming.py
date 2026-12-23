"""Data Streaming deployer: Apache SeaTunnel (Zeta engine) behind oauth2-proxy.

Deployed only when the administrator enables the streaming engine in the CLI.
Installs two Helm releases in the ``data-streaming`` namespace:

* ``data-streaming-oauth``: oauth2-proxy (Keycloak) in front of the SeaTunnel UI.
  This release also carries the ExternalSecrets, so it is installed first.
* ``data-streaming``: SeaTunnel master/worker cluster from the local chart
  ``charts/data_services_charts/data_streaming/seatunnel``.
"""
import argparse
import json
import logging
import os
import subprocess
import sys
import time
from datetime import datetime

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
logger = logging.getLogger('data_streaming_deployer')

class PlatformDataStreaming:
    def __init__(self, chart_version, customer, metadata_collector, cloud_provider, domain_name,
                 project_id=None, cluster_name=None, kube_config_path=None,
                 app_version=None, oauth2_proxy_chart_version=None,
                 image_repository="docker.io/m7xlab/fast2dev-data-streaming", image_tag=None,
                 dwh_type="bigquery", size=None,
                 namespace="data-streaming", dry_run=False, platform_environment=None, **_extra):
        self.deployment_environment = "data-services"
        self.cloud_provider = cloud_provider
        self.domain_name = domain_name
        self.namespace = namespace
        self.customer = customer
        self.metadata_collector = metadata_collector
        self.dry_run = dry_run
        self.state = None

        self.project_id = project_id
        self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
        self.kube_config = kube_config_path if kube_config_path else f'/tmp/{self.cluster_name}-kubeconfig.yaml'
        if not os.path.exists(self.kube_config):
            logger.warning(f"Kubeconfig file not found at {self.kube_config}. Deployment may fail.")

        self.secret_file = str(vault_structure_path(customer))
        if not os.path.exists(self.secret_file):
            raise FileNotFoundError(f"Secret file not found: {self.secret_file}")

        self.customer_root_domain = f"{self.customer}.{self.domain_name}"
        self.ingress_host = f"streaming.{self.customer_root_domain}"
        realm = f"https://login.{self.customer_root_domain}/realms/{self.customer}"
        self.oauth_realm_url = realm
        self.oauth_auth_url = f"{realm}/protocol/openid-connect/auth"
        self.oauth_certs_url = f"{realm}/protocol/openid-connect/certs"
        self.oauth_token_url = f"{realm}/protocol/openid-connect/token"
        self.oauth_callback_url = f"https://{self.ingress_host}/oauth2/callback"

        self.chart_version = chart_version
        self.app_version = app_version or chart_version
        self.image_repository = image_repository
        self.image_tag = image_tag or self.app_version
        self.dwh_type = dwh_type
        self.platform_environment = resolve_environment(platform_environment, cloud_provider)
        self.size = {**service_size("data_streaming", self.platform_environment), **(size or {})}

        self.deployment_name = "data-streaming"
        self.oauth_deployment_name = "data-streaming-oauth"
        self.chart_path = "charts/data_services_charts/data_streaming/seatunnel"
        self.chart_name = "seatunnel"
        self.oauth_chart_repo_name = "oauth2-proxy"
        self.oauth_chart_name = "oauth2-proxy/oauth2-proxy"
        self.oauth_chart_repo = "https://oauth2-proxy.github.io/manifests"
        self.oauth_chart_version = oauth2_proxy_chart_version or "10.7.4"

        base = "charts/data_services_charts/data_streaming"
        self.values_template = f"{base}/template_values.yaml"
        self.values_path = f"{base}/values.yaml"
        self.oauth_values_template = f"{base}/template_oauth2proxy_values.yaml"
        self.oauth_values_path = f"{base}/oauth2proxy_values.yaml"
        for path in (self.values_template, self.oauth_values_template, self.chart_path):
            if not os.path.exists(path):
                raise FileNotFoundError(f"Required path not found: {path}")

        self.s3_endpoint = "http://object-storage-svc.global-object-storage.svc.cluster.local:9000"
        self.app_name = "seatunnel"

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

    def get_secret_from_vault(self, secret_name, secret_path):
        with open(self.secret_file, 'r') as f:
            current = json.load(f)
        for part in secret_path.strip('/').split('/'):
            if part not in current:
                raise KeyError(
                    f"Path {secret_path} not found in vault structure. "
                    "Regenerate the vault secrets so the data-streaming entries exist."
                )
            current = current[part]
        if secret_name not in current:
            raise KeyError(f"Secret {secret_name} not found at path {secret_path}")
        return current[secret_name]

    def _wait_for_secrets(self, names, timeout_seconds=300, poll_interval=5):
        if self.dry_run:
            return
        deadline = time.monotonic() + timeout_seconds
        missing = list(names)
        while time.monotonic() < deadline:
            missing = [
                n for n in names
                if subprocess.run(
                    ["kubectl", "get", "secret", n, "-n", self.namespace, "--kubeconfig", self.kube_config],
                    capture_output=True, text=True,
                ).returncode != 0
            ]
            if not missing:
                logger.info(f"Secrets ready: {', '.join(names)}")
                return
            logger.info(f"Waiting for secrets: {', '.join(missing)}")
            time.sleep(poll_interval)
        raise RuntimeError(
            f"Secrets not created after {timeout_seconds}s: {', '.join(missing)}. "
            f"Check ExternalSecrets in namespace {self.namespace} (kubectl get externalsecret)."
        )

    def render_oauth_values(self, sso_client_id):
        dns_provider = ""
        if self.state is not None:
            dns_provider = self.state.config.get('secrets_dns_provider', "") or ""
        self.render_template(self.oauth_values_template, self.oauth_values_path, {
            'chart_name': self.oauth_chart_name,
            'chart_repo': self.oauth_chart_repo,
            'chart_version': self.oauth_chart_version,
            'seatunnel_release': self.deployment_name,
            'namespace': self.namespace,
            'customer': self.customer,
            'customer_root_domain': self.customer_root_domain,
            'ingress_host': self.ingress_host,
            'sso_client_id': sso_client_id,
            'oauth_realm_url': self.oauth_realm_url,
            'oauth_auth_url': self.oauth_auth_url,
            'oauth_certs_url': self.oauth_certs_url,
            'oauth_token_url': self.oauth_token_url,
            'oauth_callback_url': self.oauth_callback_url,
            'cloud_provider': self.cloud_provider,
            'dns_provider': dns_provider,
            'dwh_type': self.dwh_type,
        })

    def render_values(self, s3_bucket):
        self.render_template(self.values_template, self.values_path, {
            'chart_name': self.chart_name,
            'chart_version': self.chart_version,
            'image_repository': self.image_repository,
            'image_tag': self.image_tag,
            'dwh_type': self.dwh_type,
            's3_endpoint': self.s3_endpoint,
            's3_bucket': s3_bucket,
            **self.size,
        })

    def helm_install(self, release, chart, values_path, version=None):
        command = ["helm", "upgrade", "-i", release, chart]
        if version:
            command += ["--version", version]
        command += [
            "--namespace", self.namespace, "--create-namespace",
            "--wait", "--timeout", "30m",
            "--values", values_path,
            "--kubeconfig", self.kube_config,
        ]
        self.execute_command(command)
        logger.info(f"Successfully deployed {release} in namespace {self.namespace}")

    def run(self):
        logger.info(f"Starting Data Streaming deployment for customer: {self.customer}")
        try:
            sso_client_id = self.get_secret_from_vault(
                "ClientID", "/idp-sso/sso-clients-secrets/data-streaming/")
            s3_bucket = self.get_secret_from_vault(
                "bucket", "/data-streaming/buckets-secrets/")

            self.render_oauth_values(sso_client_id)
            add_or_keep_helm_repo(self.oauth_chart_repo_name, self.oauth_chart_repo)
            self.execute_command(["helm", "repo", "update", self.oauth_chart_repo_name])
            self.helm_install(self.oauth_deployment_name, self.oauth_chart_name,
                              self.oauth_values_path, version=self.oauth_chart_version)

            self._wait_for_secrets([
                "data-streaming-sso-secrets",
                "data-streaming-engine-secrets",
                "data-streaming-checkpoint-secrets",
                *(["data-streaming-sink-motherduck"] if self.dwh_type == "motherduck" else []),
            ])

            self.render_values(s3_bucket)
            self.helm_install(self.deployment_name, self.chart_path, self.values_path)

            if not self.dry_run:
                wait_for_pods_ready(
                    label_selector=f"app.kubernetes.io/instance={self.deployment_name}",
                    namespace=self.namespace,
                    kubeconfig=self.kube_config,
                    timeout_seconds=900,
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
            logger.info("Data Streaming deployment completed successfully")
            return "Data Streaming deployed successfully"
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
            project_id=args.project_id,
            cluster_name=args.cluster_name,
            kube_config_path=args.kube_config_path,
            platform_environment=getattr(args, 'environment', None),
            image_tag=args.image_tag,
            dwh_type=args.dwh_type,
            namespace=args.namespace,
        )


def main():
    parser = argparse.ArgumentParser(description="Deploy the Fast2.Dev data streaming engine (Apache SeaTunnel)")
    parser.add_argument('--customer', required=True)
    parser.add_argument('--chart_version', default='3.1.0')
    parser.add_argument('--cloud_provider', required=True, choices=['gcp', 'aws', 'azure', 'self-managed'])
    parser.add_argument('--domain_name', required=True)
    parser.add_argument('--project_id')
    parser.add_argument('--cluster_name')
    parser.add_argument('--kube_config_path')
    parser.add_argument('--image_tag')
    parser.add_argument('--dwh_type', default='bigquery')
    parser.add_argument('--namespace', default='data-streaming')
    parser.add_argument('--environment', choices=ENVIRONMENTS, default=None, help='Platform environment used for sizing (production or development)')
    args = parser.parse_args()

    class _NoMetadata:
        def add_deployment_record(self, record):
            pass

    args.metadata_collector = _NoMetadata()
    try:
        print(PlatformDataStreaming.from_cli_args(args).run())
    except Exception as e:
        logger.error(f"Deployment failed: {str(e)}")
        sys.exit(1)


if __name__ == "__main__":
    main()

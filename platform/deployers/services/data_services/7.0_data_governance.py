import os
import subprocess
import time
from datetime import datetime
import json
import logging
import sys
import argparse
from pathlib import Path
from jinja2 import Environment, FileSystemLoader, TemplateNotFound, select_autoescape
from cli.state import vault_structure_path
from utils.helm_utils import add_or_keep_helm_repo
from utils.helm_utils import wait_for_pods_ready
from utils.environment_profiles import ENVIRONMENTS, resolve_environment, service_size

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler()
    ]
)
logger = logging.getLogger('data_governance_deployer')

class DataGovernanceDeployer:
    def __init__(self, chart_version, customer, metadata_collector, cloud_provider, domain_name,
                 project_id=None, cluster_name=None, kube_config_path=None,
                 namespace="data-governance", app_version=None, opensearch_chart_version=None, opensearch_app_version=None,
                 prerequest_chart_version=None, dns_provider=None,
                 bi_system=None, data_replication_default_destination_type=None, vault_secrets=None,
                 dry_run=False, platform_environment=None
                 ):
        self.deployment_environment = "data-services"
        self.cloud_provider = cloud_provider
        self.domain_name = domain_name
        self.namespace = namespace
        self.customer = customer
        self.metadata_collector = metadata_collector
        self.chart_version = chart_version
        self.app_version = app_version
        self.bi_system = bi_system
        self.data_replication_default_destination_type = data_replication_default_destination_type
        self.vault_secrets = vault_secrets
        self.dry_run = dry_run
        self.platform_environment = resolve_environment(platform_environment, cloud_provider)
        self.size = service_size("data_governance", self.platform_environment)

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
                self.data_governance_k8s_sa = f"data-governance-k8s-sa@{self.project_id}.iam.gserviceaccount.com"
                self.monitoring_k8s_sa = f"monitoring-k8s-sa@{self.project_id}.iam.gserviceaccount.com"
                logger.info(f"Configured for GCP with project ID: {self.project_id}")
            elif self.cloud_provider == "aws":
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                self.data_governance_k8s_sa = None
                self.monitoring_k8s_sa = None
                logger.info(f"Configured for AWS with cluster: {self.cluster_name}")
            elif self.cloud_provider == "azure":
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                self.data_governance_k8s_sa = None
                self.monitoring_k8s_sa = None
                logger.info(f"Configured for Azure with cluster: {self.cluster_name}")
            elif self.cloud_provider == "self-managed":
                self.project_id = None
                self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-platform"
                self.data_governance_k8s_sa = None
                self.monitoring_k8s_sa = None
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
        self.ingress_host = f"datahub.{self.customer_root_domain}"
        self.ingress_host_gsm = f"datahub-gsm.{self.customer_root_domain}"
        self.data_services_admin_email = f"root-fast2dev-data-governance-admin@{self.customer_root_domain}"
        self.oauth_realm_url = f"https://login.{self.customer_root_domain}/realms/{self.customer}/.well-known/openid-configuration"

        # Chart versions and paths
        self.data_governance_chart_version = chart_version
        self.data_governance_app_version = app_version if app_version else "v1.0.0"
        self.data_governance_deployment_name = "data-governance"
        self.data_governance_chart_repo_name = "datahub"
        self.data_governance_chart_name = "datahub/datahub"
        self.data_governance_chart_repo = "https://helm.datahubproject.io/"
        self.data_governance_values_path = "charts/data_services_charts/data_governance/dh_values.yaml"
        self.data_governance_render_template_values_path = "charts/data_services_charts/data_governance/template_dh_values.yaml"

        # Prerequisites chart
        self.data_governance_prerequest_chart_version = prerequest_chart_version if prerequest_chart_version else ""
        self.data_governance_prerequest_deployment_name = "data-governance-sys"
        self.data_governance_prerequest_chart_repo_name = "datahub"
        self.data_governance_prerequest_chart_name = "datahub/datahub-prerequisites"
        self.data_governance_prerequest_chart_repo = "https://helm.datahubproject.io/"
        self.data_governance_prerequest_values_path = "charts/data_services_charts/data_governance/dh_prerequisites_values.yaml"
        self.data_governance_prerequest_render_template_values_path = "charts/data_services_charts/data_governance/template_dh_prerequisites_values.yaml"

        # Kafka (CloudPirates chart — replaces Bitnami legacy from DH prerequisites)
        self.data_governance_kafka_chart_version = "0.1.6"
        self.data_governance_kafka_deployment_name = "data-governance-sys-kafka"
        self.data_governance_kafka_chart_repo_name = "cloudpirates"
        self.data_governance_kafka_chart_name = "cloudpirates/kafka"
        self.data_governance_kafka_chart_repo = "oci://registry-1.docker.io/cloudpirates/kafka"
        self.data_governance_kafka_values_path = "charts/data_services_charts/data_governance/kafka_values.yaml"
        self.data_governance_kafka_render_template_values_path = "charts/data_services_charts/data_governance/template_kafka_values.yaml"

        # DNS provider — used to gate the self-managed truststore Job (only needed for coredns setups)
        self.dns_provider = dns_provider

        # OpenSearch
        self.data_governance_opensearch_chart_version = opensearch_chart_version if opensearch_chart_version else "3.10.0"
        self.data_governance_opensearch_app_version = opensearch_app_version if opensearch_app_version else "3.10.0"
        self.data_governance_opensearch_deployment_name = "data-governance-opensearch"
        self.data_governance_opensearch_chart_repo_name = "opensearch"
        self.data_governance_opensearch_chart_name = "opensearch/opensearch"
        self.data_governance_opensearch_chart_repo = "https://opensearch-project.github.io/helm-charts"
        self.data_governance_opensearch_values_path = "charts/data_services_charts/data_governance/opensearch_values.yaml"
        self.data_governance_opensearch_render_template_values_path = "charts/data_services_charts/data_governance/template_opensearch_values.yaml"

        # Extra Data Governance values
        self.data_governance_extra_chart_repo_name = "kube-core"
        self.data_governance_extra_chart_name = "kube-core/raw"
        self.data_governance_extra_chart_repo = "https://kube-core.github.io/helm-charts"
        self.data_governance_extra_chart_version = "0.1.1"
        self.data_governance_extra_deployment_name = "data-governance-extra"
        self.data_governance_extra_values_path = "charts/data_services_charts/data_governance/values.yaml"
        self.data_governance_extra_render_template_values_path = "charts/data_services_charts/data_governance/template_values.yaml"

        # Set app_name after BI system initialization
        self.app_name = self.data_governance_chart_name.split('/')[1] if '/' in self.data_governance_chart_name else self.data_governance_chart_name

        # Validate template paths
        self._validate_template_paths()

    def _validate_template_paths(self):
        """Validate that all required template files exist"""
        required_paths = [
            self.data_governance_render_template_values_path,
            self.data_governance_prerequest_render_template_values_path,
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
            # OCI registries (oci://...) are not classic Helm repos: `helm repo add`
            # fails on them. Install straight from the OCI reference instead.
            if chart_name.startswith("oci://"):
                chart_ref = chart_name
            elif chart_repo.startswith("oci://"):
                chart_ref = chart_repo
            else:
                chart_ref = chart_name
                add_or_keep_helm_repo(chart_repo_name, chart_repo)
                self.execute_command(["helm", "repo", "update", chart_repo_name])

            # Formulate the Helm upgrade command properly as a list
            helm_command = [
                "helm", "upgrade", "-i", deployment_name, chart_ref,
                "--version", chart_version,
                "--namespace", namespace,
                "--create-namespace",
                "--wait",
                "--timeout", "30m",
                "--values", values_path,
                "--kubeconfig", self.kube_config
            ]
            self.execute_command(helm_command)
            logger.info(f"Successfully deployed {deployment_name} in namespace {namespace}")
        except Exception as e:
            logger.error(f"Failed to deploy {deployment_name}: {str(e)}")
            raise

    def deploy_extra_resources(self):
        """Deploy the kube-core/raw chart which turns the `manifests:` list into actual k8s resources
        (ExternalSecret for vault bridges, ServiceAccount + Role + RoleBinding for truststore Job, the
        post-deploy Job itself)."""
        values_path = self.data_governance_extra_values_path
        logger.info(f"Deploying extra resources via {self.data_governance_extra_chart_name} from {values_path} in namespace {self.namespace}")
        if not os.path.exists(values_path):
            logger.error(f"Extra values file not found: {values_path}")
            raise FileNotFoundError(f"Extra values file not found: {values_path}")
        try:
            # The extras release contains Jobs. A Job's pod template is
            # immutable, so any change to it makes `helm upgrade` fail with
            # "field is immutable". Remove previous Jobs first; helm recreates
            # them (they are idempotent one-shot setup tasks).
            for job in ("data-governance-post-deploy", "create-java-truststore",
                        "data-governance-opensearch-replicas"):
                if self.dry_run:
                    break
                subprocess.run(
                    ["kubectl", "delete", "job", job, "--namespace", self.namespace,
                     "--ignore-not-found", "--wait=true", "--kubeconfig", self.kube_config],
                    capture_output=True, text=True,
                )
            mcp_script_before = self._mcp_script_version()
            add_or_keep_helm_repo(self.data_governance_extra_chart_repo_name, self.data_governance_extra_chart_repo)
            self.execute_command(["helm", "repo", "update", self.data_governance_extra_chart_repo_name])
            helm_command = [
                "helm", "upgrade", "-i", self.data_governance_extra_deployment_name,
                self.data_governance_extra_chart_name,
                "--version", self.data_governance_extra_chart_version,
                "--namespace", self.namespace,
                "--create-namespace",
                "--wait", "--timeout", "30m",
                "--values", values_path,
                "--kubeconfig", self.kube_config,
            ]
            self.execute_command(helm_command)
            logger.info(f"Successfully deployed extra resources in namespace {self.namespace}")
            self._restart_mcp_if_script_changed(mcp_script_before)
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

    def render_data_governance_values_file(self,
                                            data_governance_values_path,
                                            data_governance_render_template_values_path,
                                            chart_name,
                                            chart_repo,
                                            chart_version,
                                            data_governance_app_name,
                                            data_governance_app_version,
                                            ingress_host_gsm,
                                            ingress_host,
                                            data_governance_default_admin_user,
                                            data_governance_root_user,
                                            data_governance_root_password,
                                            data_governance_viewer_user,
                                            data_governance_viewer_password,
                                            data_governance_db_username,
                                            data_governance_db_name,
                                            data_governance_db_url,
                                            data_governance_db_host,
                                            data_governance_db_host_for_client,
                                            data_governance_db_port,
                                            bi_system,
                                            data_replication_default_destination_type,
                                            dns_provider=None
                                            ):
        """Render the Data Governance values file from template"""
        logger.info("Rendering Data Governance values file from template")
        try:
            context = {
                'namespace': self.namespace,
                'customer': self.customer,
                'customer_root_domain': self.customer_root_domain,
                'domain_name': self.domain_name,
                'cloud_provider': self.cloud_provider,
                'monitoring_k8s_sa': self.monitoring_k8s_sa,
                'chart_name': chart_name,
                'chart_repo': chart_repo,
                'chart_version': chart_version,
                'bi_system': bi_system,
                'data_replication_default_destination_type': data_replication_default_destination_type,
                'vault_secrets': self.vault_secrets,
                'data_governance_deployment_name': self.data_governance_deployment_name,
                'data_governance_app_name': data_governance_app_name,
                'data_governance_app_version': data_governance_app_version,
                'dns_provider': dns_provider,
                'ingress_host_gsm': ingress_host_gsm,
                'ingress_host': ingress_host,
                'data_governance_default_admin_user': data_governance_default_admin_user,
                'data_governance_root_user': data_governance_root_user,
                'data_governance_root_password': data_governance_root_password,
                'data_governance_viewer_user': data_governance_viewer_user,
                'data_governance_viewer_password': data_governance_viewer_password,
                'oauth_realm_url': self.oauth_realm_url,
                'data_governance_db_username': data_governance_db_username,
                'data_governance_db_name': data_governance_db_name,
                'data_governance_db_url': data_governance_db_url,
                'data_governance_db_host': data_governance_db_host,
                'data_governance_db_host_for_client': data_governance_db_host_for_client,
                'data_governance_db_port': data_governance_db_port
            }
            
            # Ensure output directory exists
            output_dir = os.path.dirname(data_governance_values_path)
            if not os.path.exists(output_dir):
                logger.info(f"Creating output directory: {output_dir}")
                os.makedirs(output_dir, exist_ok=True)
            
            self.render_template(data_governance_render_template_values_path, data_governance_values_path, context)
            logger.info(f"Successfully rendered Data Governance values file to {data_governance_values_path}")
        except Exception as e:
            logger.error(f"Failed to render Data Governance values file: {str(e)}")
            raise

    def render_data_governance_prerequest_values_file(self):
        """Render DataHub prerequisites values file from template."""
        logger.info("Rendering DataHub prereqs values file")
        try:
            context = {
                'namespace': self.namespace,
                'customer': self.customer,
                'customer_root_domain': self.customer_root_domain,
                'domain_name': self.domain_name,
                'cloud_provider': self.cloud_provider,
                'chart_name': self.data_governance_prerequest_chart_name,
                'chart_repo': self.data_governance_prerequest_chart_repo,
                'chart_version': self.data_governance_prerequest_chart_version,
            }
            self.render_template(
                self.data_governance_prerequest_render_template_values_path,
                self.data_governance_prerequest_values_path,
                context,
            )
            logger.info(f"Successfully rendered DataHub prereqs values to {self.data_governance_prerequest_values_path}")
        except Exception as e:
            logger.error(f"Failed to render DataHub prereqs values: {str(e)}")
            raise

    def render_data_governance_opensearch_values_file(self):
        """Render OpenSearch values file from template.
        Credentials are NEVER inlined in the rendered values file — they are
        always loaded via ExternalSecret → k8s Secret → mounted into the pod via
        envFrom/valueFrom. The deployer does NOT fetch passwords from vault.
        - basicAuth.existingSecret:     data-governance-datahub-sys-es-elastic-user
            (populated by ExternalSecret hashicorp-data-governance-datahub-sys-es-elastic-user
            from vault /data-governance/datahub-sys-es-elastic-user)
        - OPENSEARCH_INITIAL_ADMIN_PASSWORD: mounted from
            data-governance-datahub-sys-es-elastic-user (key `password`)"""
        logger.info("Rendering OpenSearch values file")
        try:
            context = {
                'namespace': self.namespace,
                'customer': self.customer,
                'customer_root_domain': self.customer_root_domain,
                'domain_name': self.domain_name,
                'cloud_provider': self.cloud_provider,
                'chart_name': self.data_governance_opensearch_chart_name,
                'chart_repo': self.data_governance_opensearch_chart_repo,
                'chart_version': self.data_governance_opensearch_chart_version,
                'opensearch_version': self.data_governance_opensearch_app_version,
            }
            self.render_template(
                self.data_governance_opensearch_render_template_values_path,
                self.data_governance_opensearch_values_path,
                context,
            )
            logger.info(f"Successfully rendered OpenSearch values to {self.data_governance_opensearch_values_path}")
        except Exception as e:
            logger.error(f"Failed to render OpenSearch values: {str(e)}")
            raise

    def render_data_governance_kafka_values_file(self):
        """Render Kafka values file from template. Credentials sourced from k8s Secret
        data-governance-kafka-secrets (populated by ExternalSecret from vault
        /data-governance/kafka-secrets)."""
        logger.info("Rendering Kafka values file")
        try:
            context = {
                'namespace': self.namespace,
                'chart_name': self.data_governance_kafka_chart_name,
                'chart_repo': self.data_governance_kafka_chart_repo,
                'chart_version': self.data_governance_kafka_chart_version,
            }
            self.render_template(
                self.data_governance_kafka_render_template_values_path,
                self.data_governance_kafka_values_path,
                context,
            )
            logger.info(f"Successfully rendered Kafka values to {self.data_governance_kafka_values_path}")
        except Exception as e:
            logger.error(f"Failed to render Kafka values: {str(e)}")
            raise

    AIRFLOW_NAMESPACE = "data-orchestration"
    AIRFLOW_RELEASE = "data-orchestration"
    AIRFLOW_CONNECTIONS_EXTERNAL_SECRET = "hashicorp-data-orchestration-system-connection-secrets"
    AIRFLOW_CONNECTIONS_SECRET = "airflow-system-connections"
    AIRFLOW_DATAHUB_CONNECTION_KEY = "AIRFLOW_CONN_DATAHUB_REST_DEFAULT"

    MCP_DEPLOYMENT = "data-governance-datahub-mcp"
    MCP_SCRIPT_CONFIGMAP = "data-governance-datahub-mcp-fast2dev"

    def _mcp_script_version(self):
        result = self._kubectl(
            "get", "configmap", self.MCP_SCRIPT_CONFIGMAP, "--namespace", self.namespace,
            "--ignore-not-found", "-o", "jsonpath={.metadata.resourceVersion}",
        )
        return result.stdout.strip() if result.returncode == 0 else ""

    def _restart_mcp_if_script_changed(self, before):
        """The MCP server loads its wrapper script once at start, so a changed script needs a new pod."""
        after = self._mcp_script_version()
        if not before or not after or before == after:
            return
        restarted = self._kubectl(
            "rollout", "restart", "deployment", self.MCP_DEPLOYMENT, "--namespace", self.namespace,
        )
        if restarted.returncode != 0:
            logger.warning(f"Could not restart the DataHub MCP server: {restarted.stderr.strip()}")
            return
        logger.info("DataHub MCP server restarted to load the updated script")

    def _kubectl(self, *args, timeout=None):
        if self.dry_run:
            return subprocess.CompletedProcess(["kubectl", *args], 1, stdout="", stderr="dry-run")
        return subprocess.run(
            ["kubectl", *args, "--kubeconfig", self.kube_config],
            capture_output=True, text=True, timeout=timeout,
        )

    def _airflow_has_datahub_connection(self):
        result = self._kubectl(
            "get", "secret", self.AIRFLOW_CONNECTIONS_SECRET, "--namespace", self.AIRFLOW_NAMESPACE,
            "-o", "go-template={{range $k, $v := .data}}{{$k}}{{\"\\n\"}}{{end}}",
        )
        return result.returncode == 0 and self.AIRFLOW_DATAHUB_CONNECTION_KEY in result.stdout.split()

    def sync_airflow_datahub_connection(self, job_timeout="30m", sync_attempts=24, sync_interval=5):
        """Hand the DataHub connection written by the post-deploy Job to an already running Airflow.

        Airflow is deployed before DataHub and reads its system connections only at pod start, and
        the ExternalSecret refreshes once a day. After the Job has stored the connection in Vault,
        refresh the ExternalSecret now and restart Airflow once, when the connection is new.
        """
        if self.dry_run:
            logger.info("[DRY-RUN] Would sync the DataHub connection into Airflow")
            return False
        found = self._kubectl(
            "get", "externalsecret", self.AIRFLOW_CONNECTIONS_EXTERNAL_SECRET,
            "--namespace", self.AIRFLOW_NAMESPACE,
        )
        if found.returncode != 0:
            logger.info("Airflow is not deployed; skipping the DataHub connection sync")
            return False
        if self._airflow_has_datahub_connection():
            logger.info("Airflow already has the DataHub connection")
            return False
        waited = self._kubectl(
            "wait", "--for=condition=complete", "job/data-governance-post-deploy",
            "--namespace", self.namespace, f"--timeout={job_timeout}",
        )
        if waited.returncode != 0:
            logger.warning("Post-deploy Job did not complete in time; Airflow gets the DataHub connection "
                           "on the next daily secret refresh and restart")
            return False
        self._kubectl(
            "annotate", "externalsecret", self.AIRFLOW_CONNECTIONS_EXTERNAL_SECRET,
            "--namespace", self.AIRFLOW_NAMESPACE, f"force-sync={int(time.time())}", "--overwrite",
        )
        for _ in range(sync_attempts):
            if self._airflow_has_datahub_connection():
                break
            time.sleep(sync_interval)
        else:
            logger.warning("DataHub connection did not reach the Airflow connections Secret")
            return False
        restarted = self._kubectl(
            "rollout", "restart", "deployment,statefulset",
            "--namespace", self.AIRFLOW_NAMESPACE, "-l", f"release={self.AIRFLOW_RELEASE}",
        )
        if restarted.returncode != 0:
            logger.warning(f"Could not restart Airflow: {restarted.stderr.strip()}")
            return False
        logger.info("Airflow restarted with the DataHub connection")
        return True

    def _datahub_installed(self):
        """True when the DataHub release already exists in the cluster."""
        if self.dry_run:
            return False
        result = subprocess.run(
            ["helm", "status", self.data_governance_deployment_name, "--namespace", self.namespace,
             "--kubeconfig", self.kube_config],
            capture_output=True, text=True,
        )
        return result.returncode == 0

    def render_extra_values_file(self, post_deploy=True):
        """Render the extra values file from template (vault bridges, truststore, post-deploy Job).

        With ``post_deploy=False`` only the resources DataHub needs before it starts are rendered;
        the MCP server and the post-deploy Jobs need a running DataHub and OpenSearch.
        """
        logger.info("Rendering extra values file from template")
        try:
            context = {
                'chart_name': self.data_governance_extra_chart_name,
                'chart_repo': self.data_governance_extra_chart_repo,
                'chart_version': self.data_governance_extra_chart_version,
                'namespace': self.namespace,
                'customer': self.customer,
                'domain_name': self.domain_name,
                'cloud_provider': self.cloud_provider,
                'dns_provider': getattr(self, 'dns_provider', None),
                'ingress_host': self.ingress_host,
                'keycloak_issuer': self.oauth_realm_url.replace('/.well-known/openid-configuration', ''),
                'data_governance_deployment_name': self.data_governance_deployment_name,
                'data_governance_app_name': self.app_name,
                'data_governance_app_version': self.data_governance_app_version,
                'bi_system': self.bi_system or 'superset',
                'data_replication_default_destination_type': self.data_replication_default_destination_type or 'bigquery',
                'vault_secrets': self.vault_secrets or '{}',
                'post_deploy': post_deploy,
            }
            output_dir = os.path.dirname(self.data_governance_extra_values_path)
            if not os.path.exists(output_dir):
                logger.info(f"Creating output directory: {output_dir}")
                os.makedirs(output_dir, exist_ok=True)
            self.render_template(
                self.data_governance_extra_render_template_values_path,
                self.data_governance_extra_values_path,
                context,
            )
            logger.info(f"Successfully rendered extra values file to {self.data_governance_extra_values_path}")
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
        """Retrieve the secret from the local vault JSON file"""
        try:
            with open(self.secret_file, 'r') as f:
                vault_data = json.load(f)
            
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
        logger.info(f"Starting Platform Data Analysis deployment for customer: {self.customer}")
        try:
            # Get secrets from vault
            logger.info("Retrieving secrets from vault")
            data_governance_default_admin_user = self.get_secret_from_vault(
                secret_name="default_admin_user",
                secret_path="/data-governance/root-secrets",
            )

            data_governance_root_user = self.get_secret_from_vault(
                secret_name="adminUser",
                secret_path="/data-governance/root-secrets",
            )
            data_governance_root_password = self.get_secret_from_vault(
                secret_name="adminPassword",
                secret_path="/data-governance/root-secrets",
            )
            data_governance_viewer_user = self.get_secret_from_vault(
                secret_name="viewerUser",
                secret_path="/data-governance/root-secrets",
            )
            data_governance_viewer_password = self.get_secret_from_vault(
                secret_name="viewerPassword",
                secret_path="/data-governance/root-secrets",
            )
            data_governance_db_username = self.get_secret_from_vault(
                secret_name="username",
                secret_path="/data-governance/database-secrets",
            )
            data_governance_db_name = self.get_secret_from_vault(
                secret_name="database",
                secret_path="/data-governance/database-secrets",
            )

            if self.bi_system:
                bi_system = self.bi_system
            else:
                bi_system = self.get_secret_from_vault(
                    secret_name="DATA_ANALYSIS_PLATFORM",
                    secret_path="/data-cicd-workflows/customer-cicd-variables",
                )
            
            if self.data_replication_default_destination_type:
                data_replication_default_destination_type = self.data_replication_default_destination_type
            else:
                data_replication_default_destination_type = self.get_secret_from_vault(
                    secret_name="DATA_WAREHOUSE_PLATFORM",
                    secret_path="/data-cicd-workflows/customer-cicd-variables",
                )
            self.bi_system = bi_system
            self.data_replication_default_destination_type = data_replication_default_destination_type

            data_governance_db_port = "5432"
            data_governance_db_host = f"fast2dev-global-psql.global-postgresql.svc.cluster.local:{data_governance_db_port}"
            data_governance_db_url = "jdbc:postgresql://fast2dev-global-psql.global-postgresql.svc.cluster.local:5432/datahub?sslmode=prefer"
            data_governance_db_host_for_client = "fast2dev-global-psql.global-postgresql.svc.cluster.local"

            # ── Pre-deploy values.yaml (vault bridges + truststore + post-deploy Job) ──
            # Reuses kube-core/raw chart, which renders the `manifests:` list as actual k8s
            # resources. Includes the ExternalSecret that materializes the
            # `data-governance-datahub-sys-es-elastic-user` secret from vault —
            # required by the OpenSearch chart's basicAuth.existingSecret below.
            logger.info("Pre-deploying values.yaml (kube-core/raw) to materialize vault-derived secrets")
            self.render_extra_values_file(post_deploy=self._datahub_installed())
            self.deploy_extra_resources()
            logger.info("values.yaml pre-deploy complete")

            # ── OpenSearch (single-node, auth wired via vault-sourced secret) ───
            logger.info(f"Search backend: OpenSearch {self.data_governance_opensearch_app_version} (chart {self.data_governance_opensearch_chart_version})")

            logger.info("Rendering OpenSearch values file")
            self.render_data_governance_opensearch_values_file()

            logger.info("Deploying OpenSearch for Data Governance")
            self.deploy_service(
                chart_repo_name=self.data_governance_opensearch_chart_repo_name,
                chart_repo=self.data_governance_opensearch_chart_repo,
                deployment_name=self.data_governance_opensearch_deployment_name,
                chart_name=self.data_governance_opensearch_chart_name,
                chart_version=self.data_governance_opensearch_chart_version,
                namespace=self.namespace,
                values_path=self.data_governance_opensearch_values_path,
            )

            logger.info("Waiting for OpenSearch to be ready (5-10 minutes for first boot)...")
            wait_for_pods_ready(
                label_selector=f"app.kubernetes.io/instance={self.data_governance_opensearch_deployment_name}",
                namespace=self.namespace,
                kubeconfig=self.kube_config,
                timeout_seconds=900,
            )

            # ── Kafka (CloudPirates chart — replaces Bitnami legacy bundled in DH prereqs) ──
            logger.info("Rendering Kafka values file")
            self.render_data_governance_kafka_values_file()

            logger.info("Deploying Kafka")
            self.deploy_service(
                chart_repo_name=self.data_governance_kafka_chart_repo_name,
                chart_repo=self.data_governance_kafka_chart_repo,
                deployment_name=self.data_governance_kafka_deployment_name,
                chart_name=self.data_governance_kafka_chart_name,
                chart_version=self.data_governance_kafka_chart_version,
                namespace=self.namespace,
                values_path=self.data_governance_kafka_values_path,
            )

            logger.info("Waiting for Kafka to be ready...")
            wait_for_pods_ready(
                label_selector=f"app.kubernetes.io/instance={self.data_governance_kafka_deployment_name}",
                namespace=self.namespace,
                kubeconfig=self.kube_config,
                timeout_seconds=600,
            )

            # ── DataHub prerequisites (Neo4j only — Kafka is deployed separately via CloudPirates chart) ─
            logger.info("Rendering DataHub prerequisites values file")
            self.render_data_governance_prerequest_values_file()

            logger.info("Deploying DataHub prerequisites")
            self.deploy_service(
                chart_repo_name=self.data_governance_prerequest_chart_repo_name,
                chart_repo=self.data_governance_prerequest_chart_repo,
                deployment_name=self.data_governance_prerequest_deployment_name,
                chart_name=self.data_governance_prerequest_chart_name,
                chart_version=self.data_governance_prerequest_chart_version,
                namespace=self.namespace,
                values_path=self.data_governance_prerequest_values_path,
            )

            logger.info("Waiting for DataHub prerequisites pods to be ready...")
            wait_for_pods_ready(
                label_selector="app.kubernetes.io/name=opensearch",
                namespace=self.namespace,
                kubeconfig=self.kube_config,
                timeout_seconds=900,
            )

            # ── DataHub main chart (GMS, frontend, MAE, etc.) ─────────────
            logger.info("Rendering DataHub main values file")
            self.render_data_governance_values_file(
                data_governance_values_path=self.data_governance_values_path,
                data_governance_render_template_values_path=self.data_governance_render_template_values_path,
                chart_name=self.data_governance_chart_name,
                chart_repo=self.data_governance_chart_repo,
                chart_version=self.data_governance_chart_version,
                data_governance_app_name=self.app_name,
                data_governance_app_version=self.data_governance_app_version,
                ingress_host_gsm=self.ingress_host_gsm,
                ingress_host=self.ingress_host,
                data_governance_default_admin_user=data_governance_default_admin_user,
                data_governance_root_user=data_governance_root_user,
                data_governance_root_password=data_governance_root_password,
                data_governance_viewer_user=data_governance_viewer_user,
                data_governance_viewer_password=data_governance_viewer_password,
                data_governance_db_username=data_governance_db_username,
                data_governance_db_name=data_governance_db_name,
                data_governance_db_url=data_governance_db_url,
                data_governance_db_host=data_governance_db_host,
                data_governance_db_host_for_client=data_governance_db_host_for_client,
                data_governance_db_port=data_governance_db_port,
                bi_system=bi_system,
                data_replication_default_destination_type=data_replication_default_destination_type,
                dns_provider=self.dns_provider,
            )

            logger.info("Deploying DataHub (GMS, frontend, MAE, etc.)")
            self.deploy_service(
                chart_repo_name=self.data_governance_chart_repo_name,
                chart_repo=self.data_governance_chart_repo,
                deployment_name=self.data_governance_deployment_name,
                chart_name=self.data_governance_chart_name,
                chart_version=self.data_governance_chart_version,
                namespace=self.namespace,
                values_path=self.data_governance_values_path,
            )

            logger.info("Waiting for DataHub to be ready (10-15 minutes for first boot)...")
            wait_for_pods_ready(
                # Pods carry instance=<release>; restrict to the long-running
                # components (system-update Job pods never become Ready).
                label_selector=(
                    f"app.kubernetes.io/instance={self.data_governance_deployment_name},"
                    "app.kubernetes.io/name in (datahub-gms,datahub-frontend,acryl-datahub-actions)"
                ),
                namespace=self.namespace,
                kubeconfig=self.kube_config,
                timeout_seconds=1800,
            )

            # ── Extras: vault bridges, truststore, post-deploy Job ────────
            logger.info("Rendering extra values file (vault bridges, truststore, post-deploy Job)")
            self.render_extra_values_file()

            logger.info("Applying extra resources in namespace " + self.namespace)
            self.deploy_extra_resources()
            self.sync_airflow_datahub_connection()

            logger.info(f"Data Governance deployment complete for customer {self.customer}")
            return "Platform Data Governance deployed successfully"
        except Exception as e:
            logger.error(f"Data Governance deployment halted: {e}")
            raise
        finally:
            logger.info("Data Governance run() attempt complete")

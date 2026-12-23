"""Fast2Dev Control Plane deployer (Stage 18).

Mirrors the structure of 10.0_fast2dev_console.py but installs the new
``control_plane`` Helm chart (replacing the legacy ``user_console`` chart).
The CLI discovers this module by filename pattern ``12.0_control_plane``
via ``deployers/services/data_services/{service_file}.py``
(see ``platform/cli/main.py:2709``).
"""
from __future__ import annotations

import base64
import io
import logging
import os
import subprocess
import re
import tarfile
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from utils import readiness

logger = logging.getLogger("control_plane_deployer")
if not logger.handlers:
    logger.addHandler(logging.StreamHandler())
    logger.setLevel(logging.INFO)


class ControlPlaneDeployer:
    """Deploys ``chart_version`` of the Fast2Dev Control Plane chart."""

    def __init__(
        self,
        chart_version: str,
        customer: str,
        cloud_provider: str,
        domain_name: str = "fast2.dev",
        kube_config_path: str | None = None,
        cluster_name: str | None = None,
        project_id: str | None = None,
        bq_project_id: str | None = None,
        bq_audit: bool = False,
        bq_audit_warehouse_project: str | None = None,
        bq_audit_warehouse_dataset: str | None = None,
        image_version: str | None = None,
        dwh_type: str = "bigquery",
        dwh_database: str = "",
        bigquery_service_account_json: str | None = None,
        data_orchestrator_repo_url: str | None = None,
        data_model_repo_url: str | None = None,
        git_provider: str | None = None,
        airbyte_api_url: str | None = None,
        airbyte_api_username: str | None = None,
        airbyte_api_password: str | None = None,
        vault_base_url: str = "http://vault-ui.vault.svc.cluster.local:8200",
        minio_endpoint: str | None = None,
        minio_access_key: str | None = None,
        minio_secret_key: str | None = None,
        keycloak_issuer: str | None = None,
        keycloak_client_id: str = "user-console-fast2dev-data-platform",
        keycloak_client_secret: str | None = None,
        session_secret: str | None = None,
        namespace: str = "data-control-plane",
        dry_run: bool = False,
        bq_region: str | None = None,
        finops: dict[str, Any] | None = None,
        streaming_enabled: bool = False,
        analysis_enabled: bool = True,
        **_extra: Any,
    ):
        self.chart_version = chart_version
        self.customer = customer
        self.cloud_provider = cloud_provider
        self.domain_name = domain_name
        self.namespace = namespace
        self.dry_run = dry_run
        self.dwh_type = dwh_type
        self.dwh_database = dwh_database or ""
        self.bq_audit = bq_audit
        self.bq_audit_warehouse_project = bq_audit_warehouse_project
        self.bq_audit_warehouse_dataset = bq_audit_warehouse_dataset

        if cluster_name:
            self.cluster_name = cluster_name
        else:
            self.cluster_name = f"fast2dev-{customer}-platform"
        self.kube_config = (
            kube_config_path
            if kube_config_path
            else f"/tmp/{self.cluster_name}-kubeconfig.yaml"
        )

        if cloud_provider == "gcp":
            self.project_id = project_id or f"fast2dev-{customer}"
        else:
            self.project_id = project_id
        self.bq_project_id = bq_project_id or self.project_id
        self.bq_region = bq_region or ""
        self.streaming_enabled = bool(streaming_enabled)
        self.analysis_enabled = bool(analysis_enabled)

        finops = dict(finops or {})
        self.finops_enabled = dwh_type == "bigquery" and bool(finops.get("finops_enabled"))
        self.finops = {
            "enabled": self.finops_enabled,
            "project": finops.get("finops_output_project") or self.bq_project_id,
            "region": self.bq_region,
            "dataset": "fast2dev_monitoring",
            "dbt_sa_email": finops.get("dbt_sa_email") or f"dbt-sa@{self.project_id}.iam.gserviceaccount.com",
            "report_time_zone": finops.get("finops_report_time_zone") or "UTC",
            "schedule": finops.get("finops_schedule") or "15 3 * * *",
            "per_billed_tb_price": str(finops.get("finops_per_billed_tb_price") or "6.25"),
            "billing_export_enabled": bool(finops.get("finops_billing_export_enabled")),
            "billing_export_project": finops.get("finops_billing_export_project") or "",
            "billing_export_dataset": finops.get("finops_billing_export_dataset") or "",
            "billing_export_table": finops.get("finops_billing_export_table") or "",
            "billing_export_project_ids": finops.get("finops_billing_export_project_ids") or "",
            "audit_logs_enabled": bool(finops.get("finops_audit_logs_enabled")),
            "audit_logs_project": finops.get("finops_audit_logs_project") or "",
            "audit_logs_dataset": finops.get("finops_audit_logs_dataset") or "",
            "audit_logs_table": finops.get("finops_audit_logs_table") or "cloudaudit_googleapis_com_data_access",
        }
        self.bq_audit = self.finops_enabled
        self.bq_audit_warehouse_project = self.finops["project"]
        self.bq_audit_warehouse_dataset = f"{self.finops['dataset']}_bigquery_usage"

        self._explicit_image_version = image_version

        self.data_orchestrator_repo_url = data_orchestrator_repo_url or ""
        self.data_model_repo_url = data_model_repo_url or ""
        self.git_provider = git_provider or "github"
        self.airbyte_api_url = airbyte_api_url or f"https://airbyte.{customer}.{domain_name}/oauth2/start"
        self.airbyte_api_username = airbyte_api_username or ""
        self.airbyte_api_password = airbyte_api_password or ""
        self.vault_base_url = vault_base_url
        self.bigquery_service_account_json = bigquery_service_account_json or ""

        self.minio_endpoint = minio_endpoint or f"s3.{customer}.{domain_name}"
        self.minio_access_key = minio_access_key or "CHANGE_ME"
        self.minio_secret_key = minio_secret_key or "CHANGE_ME"

        self.keycloak_realm = customer
        self.keycloak_issuer = keycloak_issuer or f"https://login.{customer}.{domain_name}/realms/{customer}"
        self.keycloak_client_id = keycloak_client_id
        self.keycloak_client_secret = keycloak_client_secret or ""

        self.session_secret = session_secret

        self.repo_root = self._detect_repo_root()
        self.deployers_charts_dir = self.repo_root / "charts" / "data_services_charts"
        self.chart_dir = self.deployers_charts_dir / "data_control_plane"
        self.warehouse_stats_dir = (
            self.repo_root / "utils" / "templates" / "control_plane_warehouse_stats_template" / "bigquery_usage"
        )

        self.deployment_name = f"fast2dev-{customer}-control-plane"

    # ------------------------------------------------------------------ utils

    def _platform_version(self) -> str:
        for candidate in (self._detect_repo_root(), Path(__file__).resolve().parents[4]):
            pyproject = candidate / "pyproject.toml"
            if pyproject.is_file():
                match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject.read_text(), re.MULTILINE)
                if match:
                    return match.group(1)
        try:
            from importlib import metadata

            return metadata.version("fast2dev")
        except Exception:  # noqa: BLE001
            return ""

    def _detect_repo_root(self) -> Path:
        env = os.environ.get("FAST2DEV_REPO_ROOT")
        if env:
            return Path(env)
        cwd = Path.cwd()
        for candidate in [cwd, *cwd.parents]:
            if (candidate / "platform").is_dir() and (candidate / "charts").is_dir():
                return candidate
        return cwd

    _ARCHIVE_SKIP = {"target", "logs", "dbt_packages", "__pycache__", ".DS_Store", ".user.yml", "package-lock.yml"}

    def _warehouse_stats_archive(self) -> str:
        """Base64 tar.gz of the BigQuery monitoring dbt project, shipped to the CronJob via the chart."""
        if not self.finops_enabled:
            return ""
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for path in sorted(self.warehouse_stats_dir.rglob("*")):
                rel = path.relative_to(self.warehouse_stats_dir)
                if any(part in self._ARCHIVE_SKIP for part in rel.parts) or not path.is_file():
                    continue
                tar.add(path, arcname=str(rel))
        return base64.b64encode(buf.getvalue()).decode()

    def _render_values(self) -> Path:
        env = Environment(autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False), 
            loader=FileSystemLoader(str(self.deployers_charts_dir)),
            keep_trailing_newline=True,
        )
        template = env.get_template("data_control_plane/template_values.yaml.j2")
        # Image defaults come from the chart's own values.yaml (single source
        # of truth, bumped together with the chart) unless explicitly given.
        import yaml  # local import: only needed at render time
        chart_values = yaml.safe_load((self.chart_dir / "values.yaml").read_text()) or {}
        chart_image = chart_values.get("image", {})
        hub_services = [s.strip() for s in ((chart_values.get("mcpHub") or {}).get("services") or "").split(",") if s.strip()]
        if not self.analysis_enabled:
            hub_services = [s for s in hub_services if s != "superset"]
        self.image_repository = chart_image.get("repository", "docker.io/m7xlab/fast2dev-control-plane")
        self.image_version = self._explicit_image_version or chart_image.get("tag") or self.chart_version
        logger.info("control-plane image %s:%s", self.image_repository, self.image_version)
        rendered = template.render(
            image_repository=self.image_repository,
            customer=self.customer,
            namespace=self.namespace,
            cloud_provider=self.cloud_provider,
            domain_name=self.domain_name,
            chart_version=self.chart_version,
            image_version=self.image_version,
            project_id=self.project_id,
            bq_project_id=self.bq_project_id,
            bq_audit=str(self.bq_audit).lower(),
            bq_audit_warehouse_project=self.bq_audit_warehouse_project or "",
            bq_audit_warehouse_dataset=self.bq_audit_warehouse_dataset or "",
            dwh_type=self.dwh_type,
            dwh_database=self.dwh_database,
            bq_region=self.bq_region,
            finops=self.finops,
            streaming_enabled=str(self.streaming_enabled).lower(),
            analysis_enabled=str(self.analysis_enabled).lower(),
            mcp_hub_services=",".join(hub_services),
            warehouse_stats_archive=self._warehouse_stats_archive(),
            bigquery_service_account_json=self.bigquery_service_account_json,
            data_orchestrator_repo_url=self.data_orchestrator_repo_url,
            data_model_repo_url=self.data_model_repo_url,
            git_provider=self.git_provider,
            airbyte_api_url=self.airbyte_api_url,
            airbyte_api_username=self.airbyte_api_username,
            airbyte_api_password=self.airbyte_api_password,
            vault_base_url=self.vault_base_url,
            minio_endpoint=self.minio_endpoint,
            minio_access_key=self.minio_access_key,
            minio_secret_key=self.minio_secret_key,
            keycloak_issuer=self.keycloak_issuer,
            keycloak_realm=self.keycloak_realm,
            keycloak_client_id=self.keycloak_client_id,
            keycloak_client_secret=self.keycloak_client_secret,
            session_secret=self._session_secret(),
            cluster_name=self.cluster_name,
            platform_version=self._platform_version(),
        )
        out_path = self.chart_dir / "deploy_values.yaml"
        out_path.write_text(rendered)
        return out_path

    def _session_secret(self) -> str:
        """Keep the running install's session secret so a redeploy does not sign everyone out."""
        if self.session_secret:
            return self.session_secret
        secret = f"{self.deployment_name}-secrets"
        try:
            res = subprocess.run(
                ["kubectl", "get", "secret", secret, "-n", self.namespace, "-o", "jsonpath={.data.SESSION_SECRET}",
                 "--kubeconfig", self.kube_config],
                capture_output=True, text=True, check=False,
            )
            existing = base64.b64decode(res.stdout.strip()).decode() if res.returncode == 0 and res.stdout.strip() else ""
        except Exception:  # noqa: BLE001
            existing = ""
        self.session_secret = existing or os.urandom(48).hex()
        return self.session_secret

    def _run(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        logger.info("$ %s", " ".join(cmd))
        if self.dry_run:
            return subprocess.CompletedProcess(cmd, returncode=0, stdout="", stderr="")
        return subprocess.run(cmd, check=False, **kwargs)

    def _start_first_warehouse_stats_run(self) -> bool:
        """Run the FinOps statistics job once after install so /stats has data before the first schedule."""
        if not self.finops_enabled or self.dry_run:
            return False
        cronjob = f"{self.deployment_name[:36].rstrip('-')}-warehouse-stats"
        kubectl = ["kubectl", "--namespace", self.namespace, "--kubeconfig", self.kube_config]
        last_run = subprocess.run(
            [*kubectl, "get", "cronjob", cronjob, "-o", "jsonpath={.status.lastScheduleTime}"],
            capture_output=True, text=True, check=False,
        )
        if last_run.returncode != 0 or last_run.stdout.strip():
            return False
        first_job = f"{cronjob}-initial"
        existing = subprocess.run(
            [*kubectl, "get", "job", first_job, "-o", "name"], capture_output=True, text=True, check=False,
        )
        if existing.returncode == 0 and existing.stdout.strip():
            return False
        created = subprocess.run(
            [*kubectl, "create", "job", first_job, f"--from=cronjob/{cronjob}"],
            capture_output=True, text=True, check=False,
        )
        if created.returncode != 0:
            logger.warning("could not start the first warehouse statistics run: %s", created.stderr.strip())
            return False
        logger.info("started the first warehouse statistics run (%s)", first_job)
        return True

    def _recover_stuck_rollout(self) -> bool:
        """After a failed upgrade, replace a crash-looping pod still on the old revision, then retry once."""
        if self.dry_run:
            return False
        return bool(readiness.replace_unready_old_revision_pods(self.namespace, self.kube_config, logger.info))

    # ------------------------------------------------------------------ entry

    def run(self) -> bool:
        try:
            values_path = self._render_values()
            logger.info("rendered values at %s", values_path)

            cmd = [
                "helm",
                "upgrade",
                "--install",
                self.deployment_name,
                str(self.chart_dir),
                "--namespace",
                self.namespace,
                "--create-namespace",
                "-f",
                str(values_path),
                "--wait",
                "--kubeconfig",
                self.kube_config,
            ]
            result = self._run(cmd, capture_output=True, text=True)
            if result.returncode != 0 and self._recover_stuck_rollout():
                result = self._run(cmd, capture_output=True, text=True)
            if result.returncode != 0:
                logger.error("helm install failed: %s", result.stderr)
                return False

            logger.info(
                "control-plane deployed at %s in namespace %s (version %s)",
                self.deployment_name,
                self.namespace,
                self.chart_version,
            )
            self._start_first_warehouse_stats_run()
            return True
        except Exception as exc:  # noqa: BLE001
            logger.exception("deployment failed: %s", exc)
            return False

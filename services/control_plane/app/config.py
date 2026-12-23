"""Application settings — strict superset of the legacy dbt-init + User Console env matrix.

Source of truth for every required env var. Pydantic-settings raises ValidationError on
startup if any required var is missing, satisfying the §1 constraint that the app must
not boot without Keycloak + DB + MinIO credentials.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Literal, Optional

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- App / runtime ---
    app_env: Literal["development", "staging", "production"] = "production"
    log_level: str = "INFO"
    public_base_url: str = "https://console.data.fast2.dev"
    customer: str

    # --- Platform version check ---
    platform_version: str = ""
    version_check_enabled: bool = True
    version_check_repo: str = "m7xlab/fast2.dev-platform"
    version_check_api_url: str = "https://api.github.com"
    version_check_ttl_seconds: int = 21600

    # --- Database ---
    db_host: str
    db_port: int = 5432
    db_user: str
    db_password: SecretStr
    db_name: str
    run_migrations_on_startup: bool = True

    # --- Keycloak OIDC (REQUIRED per §1) ---
    keycloak_issuer: str
    keycloak_realm: str
    keycloak_client_id: str
    keycloak_client_secret: Optional[SecretStr] = None
    keycloak_audience: str
    keycloak_admin_group: str = "Admin"
    keycloak_data_platform_group: str = "Data Platform Services/Data_Platform"

    # --- Platform DWH ---
    platform_dwh: Literal["bigquery", "snowflake", "redshift", "fabric", "motherduck"] = "bigquery"
    cloud_provider: str = ""

    # --- BigQuery FinOps audit ---
    bq_audit_enabled: bool = False
    bq_audit_warehouse_project: Optional[str] = None
    bq_audit_warehouse_dataset: str = "fast2dev_monitoring_bigquery_usage"
    bq_audit_monitoring_dataset: str = "fast2dev_monitoring_dbt_bigquery_monitoring"
    bq_audit_warehouse_dataset_region: Optional[str] = None
    bq_audit_billing_export_enabled: bool = False
    bq_audit_dbt_sa_email: Optional[str] = None
    bq_audit_report_time_zone: str = "UTC"
    bq_audit_cache_ttl: int = 3456000
    bq_audit_warm_token: Optional[SecretStr] = None
    bq_secrets_dir: str = "/fast2dev/secrets/bigquery"

    # --- BigQuery service-account ---
    bq_project_id: Optional[str] = None
    bq_region: Optional[str] = None
    bq_sa_secret_b64: Optional[SecretStr] = None
    bq_sa_impersonate_email: Optional[str] = None

    # --- Prometheus (home-page ops snapshot) ---
    prometheus_url: str = "http://prometheus-server.monitoring.svc.cluster.local"
    platform_metrics_port: int = 9100
    metrics_timezone: str = "UTC"

    # --- Grafana ---
    grafana_base_url: Optional[str] = None
    grafana_basic_auth_user: Optional[str] = None
    grafana_basic_auth_pass: Optional[SecretStr] = None
    grafana_jwt_key_path: Optional[str] = None
    grafana_internal_url: Optional[str] = None
    cicd_namespace: str = "data-cicd-workflows"
    argo_server_url: str = ""
    grafana_api_token: Optional[SecretStr] = None

    # --- Airbyte ---
    airbyte_api_url: Optional[str] = None
    airbyte_internal_api_url: Optional[str] = None

    # --- Data streaming (SeaTunnel) ---
    streaming_enabled: bool = False
    analysis_enabled: bool = True
    data_streaming_url: Optional[str] = None
    seatunnel_internal_url: Optional[str] = None
    seatunnel_rest_user: Optional[str] = None
    seatunnel_rest_password: Optional[SecretStr] = None
    streaming_vault_role: str = "control-plane-streaming"
    streaming_vault_mount: str = "secret"
    streaming_vault_prefix: str = "data-streaming/connections"
    streaming_sink_key_path: str = "/var/secrets/bigquery/key.json"
    streaming_default_dataset: str = "streaming"
    motherduck_database: str = ""

    # --- Vault ---
    vault_base_url: Optional[str] = None
    vault_ui_enabled: bool = False
    # Vault iframe proxy public URL. The Admin Panel's
    # /admin/vault tab mounts an iframe whose ``src=`` is this URL,
    # and the FastAPI backend serves ``{prefix}/{path}`` from the
    # in-cluster Vault service. Defaults to ``/api/vault-proxy`` so a
    # fresh install renders the iframe without any chart change.
    vault_proxy_public_url: str = ""
    # In-cluster Vault service hostname used by the admin-only
    # /api/vault-proxy/* reverse proxy. The proxy terminates browser
    # traffic at https://data.fast2.dev and forwards to the in-cluster
    # Vault pod so the iframe can render Vault as a same-origin embed
    # (Vault's default X-Frame-Options: DENY blocks cross-origin
    # framing). Override via ``VAULT_PROXY_TARGET`` / ``VAULT_INTERNAL_URL``
    # in the control-plane ConfigMap.
    vault_upstream_url: str = "http://vault-ui.vault.svc.cluster.local:8200"
    # Public path the admin iframe should use to mount the
    # Vault UI. When empty (default) the admin endpoint falls back to
    # the in-cluster proxy at ``/api/vault-proxy/...``. Set this to a
    # vanity path (e.g. ``/vault-public``) only when the operator
    # explicitly wants to expose Vault via a non-default route.

    # --- Keycloak admin console ---
    keycloak_admin_url: Optional[str] = None
    stackgres_admin_url: Optional[str] = None
    # Host-only Keycloak URL (no /realms/...). Optional — when unset,
    # derived from keycloak_issuer. Used by the Admin API group listing.
    keycloak_url: Optional[str] = None
    # Master-realm admin credentials for GET /admin/realms/{realm}/groups.
    # Prefer wiring via secretKeyRef (never commit values). When unset the
    # group picker falls back to a static allow-list (still includes
    # Access Management/Users + Viewers).
    keycloak_admin_user: Optional[str] = None
    keycloak_admin_password: Optional[SecretStr] = None

    # --- Feature flags ---
    feature_bash_operator: bool = True
    feature_gke_operator: bool = True
    feature_api_operator: bool = True

    # --- DB pool tuning (was hardcoded pool_size=5, max_overflow=10).
    # Operators scale via ``DB_POOL_SIZE`` / ``DB_MAX_OVERFLOW`` /
    # ``DB_POOL_TIMEOUT`` env vars (pydantic-settings, case-insensitive).
    db_pool_size: int = 20
    db_max_overflow: int = 30
    db_pool_timeout: int = 10  # seconds before a pool checkout raises

    # --- Cookie hardening (was C2). ``f2d_access_token`` and
    # ``refresh_token`` are now HttpOnly so XSS cannot exfiltrate them.
    # ``secure`` must stay True in any TLS-fronted deployment; operators
    # running ``uvicorn app.main:app`` over plain ``http://localhost`` set
    # ``COOKIE_SECURE=false`` so the browser still accepts the cookie.
    cookie_secure: bool = True
    cookie_samesite: str = "lax"

    # --- CORS lockdown (was C3). Production allows ONLY the
    # public base URL. ``APP_ENV != "production"`` may add the localhost
    # SPA dev origins. Comma-separated env override (``CORS_ALLOWED_ORIGINS``).
    cors_allowed_origins: list[str] = Field(
        default_factory=lambda: ["https://data.fast2.dev"]
    )

    # --- MCP endpoint (/mcp) ---
    # Served for the data-mcp-hub gateway, which forwards the caller's
    # Keycloak access token. ``mcp_audiences`` are accepted in addition to
    # ``keycloak_audience`` for MCP calls only (JSON list via MCP_AUDIENCES).
    mcp_enabled: bool = True
    mcp_audiences: list[str] = Field(
        default_factory=lambda: ["data-mcp-hub-fast2dev-data-platform"]
    )

    # --- MCP hub (profile "MCP Hub" tab) ---
    # ``mcp_hub_url`` is the public endpoint users connect their AI client to;
    # empty means the hub is not deployed. Status checks call
    # ``mcp_hub_internal_url`` with the signed-in user's own token.
    mcp_hub_url: str = ""
    mcp_hub_internal_url: str = "http://data-mcp-hub.data-mcp-hub.svc.cluster.local/mcp"
    mcp_hub_services: str = "controlplane,superset,airflow,datahub,grafana,airbyte,argo,kubernetes"
    mcp_hub_audience: str = "data-mcp-hub-fast2dev-data-platform"

    # --- dbt init / mgmt ---
    dbt_init_api_key: Optional[SecretStr] = None
    data_model_repo_url: str
    group_access_token: SecretStr
    git_provider: Optional[str] = None
    data_orchestrator_base_url: str = "https://airflow.data.fast2.dev"
    data_orchestrator_api_url: str = ""
    data_orchestrator_base_user: Optional[str] = None
    data_orchestrator_base_user_password: Optional[SecretStr] = None
    data_orchestrator_repo_url: Optional[str] = None

    # Machine client that the Argo CI runner uses for POST /api/ci/projects/{name}/sync.
    ci_oidc_client_id: str = "fast2dev-cicd"

    # --- MinIO / RustFS ---
    minio_endpoint: str
    minio_access_key: str
    minio_secret_key: SecretStr
    minio_bucket_name: str

    # --- Analytics (kept for back-compat) ---
    statistics_id: Optional[str] = None

    # --- Cache / session store (Redis or Valkey). Optional — when unset
    # the app falls back to its in-process cache. ---
    redis_host: Optional[str] = None
    redis_port: int = 6379
    redis_db: int = 0
    redis_password: Optional[SecretStr] = None

    @property
    def db_dsn(self) -> str:
        return (
            f"postgresql+asyncpg://{self.db_user}:{self.db_password.get_secret_value()}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    @property
    def db_dsn_sync(self) -> str:
        return (
            f"postgresql+psycopg2://{self.db_user}:{self.db_password.get_secret_value()}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    @property
    def keycloak_jwks_url(self) -> str:
        return f"{self.keycloak_issuer.rstrip('/')}/protocol/openid-connect/certs"

    @field_validator("app_env")
    @classmethod
    def _validate_app_env(cls, v: str) -> str:
        if v not in {"development", "staging", "production"}:
            raise ValueError(f"Invalid APP_ENV: {v}")
        return v


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]


settings = get_settings()

"""Typed settings loaded from the environment."""

from __future__ import annotations

import multiprocessing
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Warehouse(StrEnum):
    """Supported dbt adapters."""

    BIGQUERY = "bigquery"
    SNOWFLAKE = "snowflake"
    REDSHIFT = "redshift"
    FABRIC = "fabric"
    POSTGRES = "postgres"
    MOTHERDUCK = "motherduck"


class LogFormat(StrEnum):
    """Log rendering mode."""

    JSON = "json"
    CONSOLE = "console"


# The service-controller populates DATA_WAREHOUSE_PLATFORM with these numeric
# codes in some deployments and the adapter name in others.
_WAREHOUSE_CODES = {
    "1": Warehouse.BIGQUERY,
    "2": Warehouse.SNOWFLAKE,
    "3": Warehouse.REDSHIFT,
    "4": Warehouse.FABRIC,
    "5": Warehouse.POSTGRES,
    "6": Warehouse.MOTHERDUCK,
}


class Settings(BaseSettings):
    """Runtime configuration for the dbt API server."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Identity -----------------------------------------------------------
    project_name: str = Field(
        default="unknown",
        validation_alias=AliasChoices("DBT_API_PROJECT_NAME", "DBT_PROJECT_NAME"),
    )
    app_version: str = Field(default="dev", validation_alias=AliasChoices("APP_VERSION"))

    # --- HTTP ---------------------------------------------------------------
    host: str = "0.0.0.0"
    port: int = Field(
        default=8585,
        validation_alias=AliasChoices("DBT_API_PORT", "DBT_SERVER_WORKER_PORT"),
    )
    # One async process is correct: the API only accepts, enqueues and reads
    # state. All dbt execution happens in Celery workers.
    api_workers: int = Field(default=1, ge=1, le=8)
    request_timeout_s: float = Field(default=30.0, gt=0)

    # --- Auth ---------------------------------------------------------------
    # Replaces the nginx sidecar. Empty user disables auth (local dev only).
    basic_auth_user: str = Field(
        default="", validation_alias=AliasChoices("DBT_API_AUTH_USER", "BASIC_AUTH_USER")
    )
    basic_auth_password: SecretStr = Field(
        default=SecretStr(""), validation_alias=AliasChoices("BASIC_AUTH_PASSWORD")
    )

    # --- Broker -------------------------------------------------------------
    # Valkey. redis:// scheme is correct: the wire protocol is unchanged.
    valkey_url: str = Field(
        default="redis://localhost:6379/0",
        validation_alias=AliasChoices("DBT_API_VALKEY_URL", "VALKEY_URL", "CELERY_BROKER_URL"),
    )
    result_ttl_s: int = Field(default=60 * 60 * 24 * 3, gt=0)

    # --- dbt project --------------------------------------------------------
    project_dir: Path = Field(
        default=Path("/data/dbt_projects"),
        validation_alias=AliasChoices("DBT_API_PROJECT_DIR", "DBT_PROJECT_DIRECTORY"),
    )
    repo_name: str = Field(
        default="",
        validation_alias=AliasChoices("DBT_API_REPO_NAME", "DBT_REPO_NAME"),
    )
    git_url: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices("DBT_API_GIT_URL", "GITLINK_SECRET"),
    )
    git_branch: str = Field(default="", validation_alias=AliasChoices("GIT_BRANCH"))
    profiles_dir: Path | None = Field(
        default=None, validation_alias=AliasChoices("DBT_PROFILES_DIR")
    )
    dbt_target: str | None = Field(
        default=None, validation_alias=AliasChoices("DBT_TARGET", "TARGET")
    )
    dbt_profile: str | None = Field(default=None, validation_alias=AliasChoices("DBT_PROFILE_NAME"))
    warehouse: Warehouse | None = Field(
        default=None,
        validation_alias=AliasChoices("DBT_API_WAREHOUSE", "DATA_WAREHOUSE_PLATFORM"),
    )

    # --- Manifest -----------------------------------------------------------
    # Built once per commit by the parse Job, then loaded via from_msgpack()
    # (~1s) instead of parsing (~60s), so every pod is byte-identical.
    manifest_path: Path = Field(
        default=Path("/data/artifacts/manifest.msgpack"),
        validation_alias=AliasChoices("DBT_API_MANIFEST_PATH", "DBT_API_ARTIFACT_PATH"),
    )
    # Parse in-process at startup if the artifact is missing. Convenient
    # locally, but slow and lets pods drift, so off by default.
    allow_inline_parse: bool = False

    # --- Concurrency --------------------------------------------------------
    # Per-pod slots. Defaults to cores, leaving one for the event loop.
    worker_concurrency: int = Field(
        default=0, validation_alias=AliasChoices("DBT_API_WORKER_CONCURRENCY")
    )
    # Fleet-wide ceiling, enforced in Valkey. The warehouse is the real limit,
    # not the pods: past this, extra pods only move the queue and add cost.
    global_max_concurrency: int = Field(
        default=16, gt=0, validation_alias=AliasChoices("DBT_API_GLOBAL_MAX_CONCURRENCY")
    )
    # Reject with 429 rather than accept unbounded work.
    max_queue_depth: int = Field(default=5000, gt=0)

    # --- Run storage --------------------------------------------------------
    run_root: Path = Field(
        default=Path("/data/runs"),
        validation_alias=AliasChoices("DBT_API_RUN_ROOT", "DBT_RUN_ROOT"),
    )
    run_ttl_s: int = Field(default=60 * 60 * 24, gt=0)
    max_log_bytes: int = Field(default=64 * 1024 * 1024, gt=0)

    # --- Observability ------------------------------------------------------
    log_level: str = Field(default="INFO", validation_alias=AliasChoices("LOG_LEVEL"))
    log_format: LogFormat = LogFormat.JSON
    metrics_enabled: bool = True
    debug: bool = Field(default=False, validation_alias=AliasChoices("DEBUG"))

    @field_validator("warehouse", mode="before")
    @classmethod
    def _normalise_warehouse(cls, v: object) -> object:
        """Accept both the numeric codes and the adapter names."""
        if v is None or v == "":
            return None
        s = str(v).strip().lower()
        return _WAREHOUSE_CODES.get(s, s)

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, v: object) -> object:
        """Normalise log level casing."""
        return str(v).upper() if v else "INFO"

    @model_validator(mode="after")
    def _resolve_defaults(self) -> Settings:
        """Fill in values that depend on other settings or the host."""
        if self.worker_concurrency <= 0:
            self.worker_concurrency = max(1, (multiprocessing.cpu_count() or 2) - 1)
        if self.debug and self.log_format is LogFormat.JSON:
            self.log_format = LogFormat.CONSOLE
        return self

    @property
    def dbt_project_path(self) -> Path:
        """Absolute path to the dbt project dbt should run against."""
        return self.project_dir / self.repo_name if self.repo_name else self.project_dir

    @property
    def auth_enabled(self) -> bool:
        """True when Basic auth credentials are configured."""
        return bool(self.basic_auth_user and self.basic_auth_password.get_secret_value())


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings singleton."""
    return Settings()

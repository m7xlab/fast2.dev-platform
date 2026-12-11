"""dbt-init Pydantic v2 schemas (Stage 5 + Phase 1 harden).

Originally ported from the Marshmallow input schemas of the removed legacy
dbt-init API.
"""
from __future__ import annotations

import json
import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

PROJECT_LEVEL_VALUES = [
    "DEV", "TEST", "QA", "UAT", "EI", "PRE", "STG", "NON_PROD", "PROD", "CORP", "RVW",
]
WORKLOAD_PLATFORM_VALUES = ["Airflow", "Composer"]
PREDEFINED_SCHEDULES = {"@once", "@hourly", "@daily", "@weekly", "@monthly", "@yearly"}
CRON_REGEX = re.compile(
    r"^(\*|([0-5]?[0-9])) (\*|([0-5]?[0-9])) (\*|([0-2]?[0-9])) "
    r"(\*|([0-3]?[0-9])) (\*|([0-1]?[0-9]|[0-6]))$"
)
PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")
BRANCH_NAME_RE = re.compile(r"^[A-Za-z0-9._/-]+$")


def _coerce_bool(v: Any) -> Any:
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        lowered = v.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off", ""}:
            return False
    return v


class _Base(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class DbtOperatorBase(_Base):
    """Shared schema (K8SInputSchema minus the discriminator)."""

    init_version: Literal["1", "2"] = "2"

    dbt_project_name: str = Field(..., min_length=1, max_length=255)
    dbt_project_owner: str = Field(..., min_length=1, max_length=255)

    gcp_project_id: Optional[str] = Field(default=None, max_length=255)
    gcp_project_region: Optional[str] = Field(default=None, max_length=255)
    gcp_project_sa_email: Optional[str] = Field(default=None, max_length=255)

    snowflake_db: Optional[str] = Field(default=None, max_length=255)
    snowflake_schema: Optional[str] = Field(default=None, max_length=255)
    snowflake_warehouse: Optional[str] = Field(default=None, max_length=255)
    snowflake_role: Optional[str] = Field(default=None, max_length=255)

    redshift_database: Optional[str] = Field(default=None, max_length=255)
    redshift_schema: Optional[str] = Field(default=None, max_length=255)

    fabric_database: Optional[str] = Field(default=None, max_length=255)
    fabric_schema: Optional[str] = Field(default=None, max_length=255)

    motherduck_database: Optional[str] = Field(default=None, max_length=255)
    motherduck_schema: Optional[str] = Field(default=None, max_length=255)

    project_level: str = Field(..., max_length=32)
    workload_platform: str = Field(..., max_length=32)

    dbt_seed_enabled: bool = False
    dbt_seed_sharding_enabled: bool = False
    dbt_source_enabled: bool = False
    dbt_snapshot_enabled: bool = False
    dbt_snapshot_sharding_enabled: bool = False
    dbt_debug: bool = False
    dbt_model_debug_log: bool = False
    data_quality_enabled: bool = False
    datahub_enabled: bool = True
    data_analysis_dbt_project_name: bool = False

    airbyte_workspace_id: Optional[str] = None
    airbyte_connection_id: list[str] = Field(default_factory=list)
    airbyte_connection_name: Optional[str] = None
    airbyte_replication_flag: bool = False
    airbyte_destination_name: Optional[str] = None
    data_warehouse_platform: Optional[str] = None

    branch_name: str = Field(..., min_length=1, max_length=255)
    data_model_repository_url: Optional[HttpUrl] = None
    dbt_dag_schedule_interval: Optional[str] = "@once"
    dbt_dag_tag: str = "PROD"
    tsb_dbt_core_image_version: str = "docker.io/m7xlab/fast2dev-dbt-workflow-core:v1.0.0"
    advanced_properties: Optional[str] = None
    reinit_project: bool = False

    @field_validator("dbt_project_name")
    @classmethod
    def _validate_project_name(cls, v: str) -> str:
        if not PROJECT_NAME_RE.match(v):
            raise ValueError(
                "dbt_project_name must match ^[A-Za-z0-9_]+$ (alphanumeric + underscore only)"
            )
        return v

    @field_validator("branch_name")
    @classmethod
    def _validate_branch_name(cls, v: str) -> str:
        if ".." in v:
            raise ValueError("branch_name must not contain '..'")
        if not BRANCH_NAME_RE.match(v):
            raise ValueError(
                "branch_name must match ^[A-Za-z0-9._/-]+$ "
                "(alphanumeric, dot, underscore, slash, hyphen)"
            )
        return v

    @field_validator("project_level")
    @classmethod
    def _validate_project_level(cls, v: str) -> str:
        if v not in PROJECT_LEVEL_VALUES:
            raise ValueError(f"project_level must be one of {PROJECT_LEVEL_VALUES}")
        return v

    @field_validator("workload_platform")
    @classmethod
    def _validate_workload(cls, v: str) -> str:
        if v not in WORKLOAD_PLATFORM_VALUES:
            raise ValueError(f"workload_platform must be one of {WORKLOAD_PLATFORM_VALUES}")
        return v

    @field_validator("dbt_dag_schedule_interval")
    @classmethod
    def _validate_schedule(cls, v: Optional[str]) -> Optional[str]:
        if v is None or v == "":
            return "@once"
        if v in PREDEFINED_SCHEDULES:
            return v
        if CRON_REGEX.match(v):
            return v
        raise ValueError(
            "Invalid schedule. Use a 5-field cron or one of "
            "@once|@hourly|@daily|@weekly|@monthly|@yearly"
        )

    @field_validator(
        "dbt_seed_enabled",
        "dbt_seed_sharding_enabled",
        "dbt_source_enabled",
        "dbt_snapshot_enabled",
        "dbt_snapshot_sharding_enabled",
        "dbt_debug",
        "dbt_model_debug_log",
        "data_quality_enabled",
        "datahub_enabled",
        "data_analysis_dbt_project_name",
        "airbyte_replication_flag",
        "reinit_project",
        mode="before",
    )
    @classmethod
    def _bool_coerce(cls, v: Any) -> Any:
        return _coerce_bool(v)

    @field_validator("airbyte_connection_id", mode="before")
    @classmethod
    def _normalize_connection_ids(cls, v: Any) -> list[str]:
        if v is None or v == "" or v == "None":
            return []
        if isinstance(v, str):
            try:
                parsed = json.loads(v)
                if isinstance(parsed, list):
                    return [str(x) for x in parsed]
            except json.JSONDecodeError:
                return [v]
            return [v]
        if isinstance(v, list):
            return [str(x) for x in v]
        return []

    @model_validator(mode="after")
    def _force_init_version_v2(self) -> "DbtOperatorBase":
        self.init_version = "2"
        return self


class K8sOperatorInput(DbtOperatorBase):
    operator: Literal["k8s"] = "k8s"
    platform_namespace: str = "data-orchestration"
    dbt_k8s_pod_name: str = Field("dbt-k8s", max_length=68)


class ApiOperatorInput(DbtOperatorBase):
    operator: Literal["api"] = "api"
    platform_namespace: str = "data-dbt-server"
    dbt_k8s_pod_name: str = Field("dbt-api", max_length=68)


class BashOperatorInput(DbtOperatorBase):
    operator: Literal["bash"] = "bash"


class GkeOperatorInput(K8sOperatorInput):  # type: ignore[misc]
    operator: Literal["gke"] = "gke"
    cluster_name: str = Field(..., max_length=255)
    cluster_zone: str = Field(..., max_length=255)
    cluster_node_count: str = Field(..., max_length=255)
    cluster_machine_type: str = Field(..., max_length=255)
    cluster_machine_disk_type: str = Field(..., max_length=255)
    network: str = Field(..., max_length=512)
    subnetwork: str = Field(..., max_length=512)
    enable_private_nodes: bool = True
    dbt_k8s_pod_name: str = Field("dbt-gke", max_length=68)

    @field_validator("enable_private_nodes", mode="before")
    @classmethod
    def _bool_gke(cls, v: Any) -> Any:
        return _coerce_bool(v)


class InitOutput(BaseModel):
    success: bool = True
    output: dict
    dbt_project_name: str
    branch_name: str
    branch_url: Optional[str] = None
    error_message: Optional[str] = None


class PlatformDefaults(BaseModel):
    platform_dwh: str
    cloud_provider: str = ""
    warehouse_database: Optional[str] = None
    gcp_project_id: Optional[str] = None
    gcp_project_region: Optional[str] = None
    gcp_project_sa_email: Optional[str] = None
    data_model_repo_url: str
    default_operator: str = "bash"
    default_namespace: str = "data-orchestration"
    operators: dict[str, bool]
    project_levels: list[str] = Field(default_factory=lambda: list(PROJECT_LEVEL_VALUES))
    workload_platforms: list[str] = Field(default_factory=lambda: list(WORKLOAD_PLATFORM_VALUES))
    schedules: list[str] = Field(default_factory=lambda: sorted(PREDEFINED_SCHEDULES))
    schedule_cron_allowed: bool = True

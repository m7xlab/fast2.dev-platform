"""Jinja renderer for dbt project init templates.

Originally ported from ``create_dbt_project`` in the removed legacy dbt-init API.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

logger = logging.getLogger("control_plane.dbt_init.renderer")

AIRFLOW_VARIABLES_TEMPLATE = {
    "k8s":  "k8s_dbt_airflow_variables.yml.j2",
    "gke":  "gke_dbt_airflow_variables.yml.j2",
    "api":  "api_dbt_airflow_variables.yml.j2",
    "bash": "bash_dbt_airflow_variables.yml.j2",
}

_TEMPLATES_DIR = Path(__file__).parent / "templates"


def yaml_scalar(value: Any) -> Any:
    if isinstance(value, str):
        return " ".join(value.splitlines()).replace("'", "''")
    return value


def _env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(_TEMPLATES_DIR)),
        undefined=StrictUndefined,
        keep_trailing_newline=True,
        autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False),
        finalize=yaml_scalar,
    )


def _safe_context(context: dict[str, Any]) -> dict[str, Any]:
    """Provide defaults so StrictUndefined templates don't blow up."""
    ctx = dict(context)
    defaults = {
        "workload_platform": "Airflow",
        "platform_namespace": "data-orchestration",
        "operator": "bash",
        "dbt_k8s_pod_name": "dbt-k8s",
        "data_model_repository_url": ctx.get("data_model_repository_url") or "",
        "dbt_dag_schedule_interval": "@once",
        "dbt_dag_tag": "PROD",
        "tsb_dbt_core_image_version": "docker.io/m7xlab/fast2dev-dbt-workflow-core:v1.1.0",
        "dbt_seed_enabled": False,
        "dbt_seed_sharding_enabled": False,
        "dbt_source_enabled": False,
        "dbt_snapshot_enabled": False,
        "dbt_snapshot_sharding_enabled": False,
        "dbt_debug": False,
        "dbt_model_debug_log": False,
        "data_quality_enabled": False,
        "datahub_enabled": True,
        "dynamic_dag": False,
        "data_warehouse_platform": "bigquery",
        "data_analysis_dbt_project_name": False,
        "airbyte_connection_id": [],
        "airbyte_replication_flag": False,
        "airbyte_workspace_id": "",
        "gcp_project_id": "",
        "gcp_project_region": "",
        "gcp_project_sa_email": "",
        "snowflake_db": "",
        "snowflake_schema": "",
        "snowflake_warehouse": "",
        "snowflake_role": "",
        "snowflake_account": "",
        "snowflake_user": "",
        "redshift_database": "",
        "redshift_schema": "",
        "fabric_database": "",
        "fabric_schema": "",
        "motherduck_database": "",
        "motherduck_schema": "",
        "cluster_name": "",
        "cluster_zone": "",
        "cluster_node_count": "",
        "cluster_machine_type": "",
        "cluster_machine_disk_type": "",
        "network": "",
        "subnetwork": "",
        "enable_private_nodes": True,
        "warehouse_dialect": "bigquery",
    }
    for k, v in defaults.items():
        ctx.setdefault(k, v)
    dwh = (ctx.get('data_warehouse_platform') or 'bigquery').lower()
    ctx['warehouse_dialect'] = {'bigquery':'bigquery','snowflake':'snowflake','redshift':'redshift','fabric':'tsql','motherduck':'duckdb'}.get(dwh, 'bigquery')
    return ctx


def render_templates(operator: str, context: dict[str, Any]) -> dict[str, str]:
    """Render Jinja templates into in-memory strings (canonical on-disk names)."""
    env = _env()
    ctx = _safe_context(context)
    out: dict[str, str] = {}
    base_template_name = AIRFLOW_VARIABLES_TEMPLATE[operator]
    out["dbt_airflow_variables.yml"] = env.get_template(base_template_name).render(**ctx)
    out["packages.yml"] = env.get_template("dbt_packages.yml.j2").render(**ctx)
    out["profiles.yml"] = env.get_template("dbt_profiles.yml.j2").render(**ctx)
    out[".sqlfluff"] = env.get_template(".sqlfluff.j2").render(**ctx)
    try:
        out[".sqlfluffignore"] = env.get_template(".sqlfluffignore.j2").render(**ctx)
    except Exception:  # noqa: BLE001
        out[".sqlfluffignore"] = "dbt_packages/\nmacros/\nlogs/\nseeds/\n"
    return out


def write_to_disk(dbt_project_name: str, rendered: dict[str, str], target: Path | None = None) -> Path:
    """Write rendered templates into ``target`` (default ``./<name>/``)."""
    dest = target or Path(f"./{dbt_project_name}")
    dest.mkdir(parents=True, exist_ok=True)
    for rel, body in rendered.items():
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    logger.info("dbt project templates written to %s", dest)
    return dest

"""Full dbt project initialization pipeline.

Async port of ``create_dbt_project`` from the removed legacy dbt-init API.

Sequence: secrets → render templates → ``dbt init`` → patch ``dbt_project.yml``
→ Airbyte v2 schema gen → git clone/branch/push (with ``reinit_project`` merge).
"""
from __future__ import annotations

import asyncio
import logging
import random
import shutil
import string
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import yaml

from app.config import settings
from app.services.dbt_init import git as git_svc
from app.services.dbt_init import renderer
from app.services.dbt_init.schema_from_airbyte import generate_schemas_from_airbyte
from app.services.dbt_init.secrets import WarehouseSecrets, merge_template_safe_secrets

logger = logging.getLogger("control_plane.dbt_init.project")

_TEMPLATES = Path(__file__).parent / "templates"
_TMP_ROOT = Path("/tmp").resolve()


def _assert_under_tmp(path: Path) -> Path:
    """Resolve ``path`` and refuse anything outside ``/tmp``."""
    resolved = path.resolve()
    if resolved != _TMP_ROOT and _TMP_ROOT not in resolved.parents:
        raise RuntimeError(f"refusing path outside /tmp: {resolved}")
    return resolved


def _safe_rmtree(path: Path) -> None:
    """``shutil.rmtree`` only after asserting the path stays under ``/tmp``."""
    resolved = _assert_under_tmp(path)
    shutil.rmtree(resolved, ignore_errors=True)


def _has_airbyte(data: dict[str, Any]) -> bool:
    ws = data.get("airbyte_workspace_id")
    ids = data.get("airbyte_connection_id") or []
    if not ws or ws in ("None", "none", ""):
        return False
    if isinstance(ids, str):
        return ids not in ("", "None")
    return bool([i for i in ids if i and i != "None"])


def _patch_dbt_project_yml(project_dir: Path, data: dict[str, Any]) -> None:
    dbt_project_file = project_dir / "dbt_project.yml"
    with open(dbt_project_file, encoding="utf-8") as fh:
        doc = yaml.safe_load(fh) or {}

    dbt_project_name = data["dbt_project_name"]
    dbt_project_owner = data["dbt_project_owner"]

    if "models" not in doc or doc["models"] is None:
        doc["models"] = {}

    for model in list(doc["models"].keys()):
        if model.startswith("+"):
            continue
        entry = doc["models"][model]
        if not isinstance(entry, dict):
            entry = {}
            doc["models"][model] = entry
        entry["+schema"] = dbt_project_name
        if data.get("data_quality_enabled"):
            entry_meta = entry.setdefault("+meta", {})
            if isinstance(entry_meta, dict):
                entry_meta["f2dq_monitored"] = True

    meta = doc["models"].setdefault("+meta", {})
    if isinstance(meta, dict):
        meta["owner"] = dbt_project_owner

    if data.get("data_quality_enabled"):
        doc["models"]["f2dq"] = {
            "enable": True,
            "+schema": dbt_project_name,
            "internal": {"+schema": dbt_project_name},
        }

    doc["vars"] = {
        "execution_date": "{{ dbt_airflow_macros.ds(timezone=none) }}",
    }
    if data.get("data_quality_enabled"):
        doc["vars"]["f2dq:save_test_history"] = True
        doc["vars"]["f2dq:retention_days"] = 180

    with open(dbt_project_file, "w", encoding="utf-8") as fh:
        yaml.safe_dump(doc, fh, default_flow_style=False, sort_keys=False)


async def _run_dbt_init(work_dir: Path, project_name: str) -> Path:
    """Run ``dbt init`` non-interactively; return the project directory."""

    def _do() -> Path:
        proc = subprocess.run(
            [
                "dbt",
                "init",
                "--skip-profile-setup",
                "--no-send-anonymous-usage-stats",
                "--quiet",
            ],
            input=f"{project_name}\n",
            text=True,
            cwd=str(work_dir),
            capture_output=True,
            check=False,
        )
        project_dir = work_dir / project_name
        if proc.returncode != 0 or not project_dir.is_dir():
            logger.warning(
                "dbt init failed (rc=%s); creating minimal scaffold. stderr=%s",
                proc.returncode,
                (proc.stderr or "")[:500],
            )
            project_dir.mkdir(parents=True, exist_ok=True)
            (project_dir / "models").mkdir(exist_ok=True)
            (project_dir / "macros").mkdir(exist_ok=True)
            (project_dir / "dbt_project.yml").write_text(
                f"name: '{project_name}'\n"
                f"version: '1.0.0'\n"
                f"config-version: 2\n"
                f"profile: '{project_name}'\n"
                f"model-paths: [\"models\"]\n"
                f"macro-paths: [\"macros\"]\n"
                f"models:\n"
                f"  {project_name}:\n"
                f"    +materialized: view\n",
                encoding="utf-8",
            )
        return project_dir

    return await asyncio.to_thread(_do)


def _apply_rendered_files(project_dir: Path, rendered: dict[str, str]) -> None:
    for key, body in rendered.items():
        dest_name = key
        for prefix in ("k8s_", "gke_", "api_", "bash_"):
            if key.startswith(prefix) and key.endswith("dbt_airflow_variables.yml"):
                dest_name = "dbt_airflow_variables.yml"
                break
        if key in ("dbt_packages.yml", "packages.yml"):
            dest_name = "packages.yml"
        if key in ("dbt_profiles.yml", "profiles.yml"):
            dest_name = "profiles.yml"
        (project_dir / dest_name).write_text(body, encoding="utf-8")


def _copy_static_assets(project_dir: Path, with_airbyte: bool) -> None:
    yamllint = _TEMPLATES / "yamllint-config.yaml.j2"
    if yamllint.exists():
        (project_dir / "yamllint-config.yaml").write_text(
            yamllint.read_text(encoding="utf-8"), encoding="utf-8"
        )
    if not (project_dir / ".sqlfluffignore").exists():
        (project_dir / ".sqlfluffignore").write_text(
            "dbt_packages/\nmacros/\nlogs/\nseeds/\n", encoding="utf-8"
        )
    if with_airbyte:
        macros_dir = project_dir / "macros"
        macros_dir.mkdir(exist_ok=True)
        tablesample = _TEMPLATES / "set_data_tablesample.sql"
        if tablesample.exists():
            shutil.copy2(tablesample, macros_dir / "set_data_tablesample.sql")


def _apply_platform_defaults(data: dict[str, Any]) -> dict[str, Any]:
    out = dict(data)
    dwh = (out.get("data_warehouse_platform") or settings.platform_dwh or "bigquery").lower()
    out["data_warehouse_platform"] = dwh
    if not out.get("data_model_repository_url"):
        out["data_model_repository_url"] = settings.data_model_repo_url

    # The GCP project serves a BigQuery warehouse or GCP-hosted workloads (GKE operator, Composer);
    # the service account is BigQuery-only.
    if dwh == "bigquery" or settings.cloud_provider == "gcp":
        if not out.get("gcp_project_id"):
            out["gcp_project_id"] = settings.bq_project_id
        if not out.get("gcp_project_region"):
            out["gcp_project_region"] = settings.bq_region
    if dwh == "bigquery":
        if not out.get("gcp_project_sa_email"):
            sa = settings.bq_sa_impersonate_email
            if not sa and settings.bq_project_id:
                sa = f"dbt-sa@{settings.bq_project_id}.iam.gserviceaccount.com"
            out["gcp_project_sa_email"] = sa

    if not out.get("branch_name"):
        out["branch_name"] = "DD_" + "".join(
            random.choices(string.ascii_uppercase + string.digits, k=8)
        )
    return out


async def create_dbt_project(operator: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Run the full init pipeline. Returns a result dict for ``InitOutput``."""
    data = _apply_platform_defaults(payload)
    project_name = data["dbt_project_name"]
    branch_name = data["branch_name"]
    # Never embed user input (branch/project) in the work path — path traversal.
    work_root = _assert_under_tmp(
        Path(tempfile.mkdtemp(prefix="cpl_init_", dir="/tmp"))
    )

    warehouse = (data.get("data_warehouse_platform") or "bigquery").lower()
    secrets = await WarehouseSecrets.load(warehouse)
    merge_template_safe_secrets(data, secrets, warehouse)

    if data.get("data_model_repository_url") and not isinstance(
        data["data_model_repository_url"], str
    ):
        data["data_model_repository_url"] = str(data["data_model_repository_url"])

    rendered = renderer.render_templates(operator, data)
    project_dir = await _run_dbt_init(work_root, project_name)
    _apply_rendered_files(project_dir, rendered)
    _patch_dbt_project_yml(project_dir, data)

    with_airbyte = _has_airbyte(data)
    _copy_static_assets(project_dir, with_airbyte=with_airbyte)

    schema_summary: dict[str, Any] = {"generated": False}
    if with_airbyte:
        try:
            schema_summary = await generate_schemas_from_airbyte(
                project_dir,
                workspace_id=str(data.get("airbyte_workspace_id")),
                connection_ids=data.get("airbyte_connection_id"),
                data_warehouse_platform=warehouse,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Airbyte schema generation failed")
            _safe_rmtree(work_root)
            return {
                "success": False,
                "error_message": f"Airbyte schema generation failed: {exc}",
                "dbt_project_name": project_name,
                "branch_name": branch_name,
                "output": {},
            }

    example = project_dir / "models" / "example"
    if example.is_dir() and schema_summary.get("generated"):
        shutil.rmtree(example, ignore_errors=True)

    try:
        push_result = await git_svc.publish_project(
            project_dir=project_dir,
            project_name=project_name,
            branch_name=branch_name,
            reinit=bool(data.get("reinit_project")),
            commit_msg=f"New {project_name} DBT Project Upload",
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("git publish failed")
        _safe_rmtree(work_root)
        return {
            "success": False,
            "error_message": str(exc),
            "dbt_project_name": project_name,
            "branch_name": branch_name,
            "output": {"schema": schema_summary},
        }

    _safe_rmtree(work_root)

    if not push_result.get("success"):
        return {
            "success": False,
            "error_message": push_result.get("error_message", "git push failed"),
            "dbt_project_name": project_name,
            "branch_name": branch_name,
            "output": {"schema": schema_summary},
        }

    if push_result.get("up_to_date"):
        return {
            "success": True,
            "up_to_date": True,
            "dbt_project_name": project_name,
            "branch_name": None,
            "branch_url": None,
            "output": {
                "status": "up_to_date",
                "message": "Schema is up to date: every Airbyte stream is already in the project.",
                "schema": schema_summary,
                "refresh": push_result.get("refresh"),
            },
        }

    return {
        "success": True,
        "dbt_project_name": project_name,
        "branch_name": branch_name,
        "branch_url": push_result.get("branch_url"),
        "output": {
            "status": "ok",
            "path": f"./{project_name}",
            "branch_url": push_result.get("branch_url"),
            "schema": schema_summary,
            "refresh": push_result.get("refresh"),
            "dag_id": f"{operator}_operator_{project_name}",
        },
    }

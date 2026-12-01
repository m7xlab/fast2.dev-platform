"""Render Airflow DAG files from the bundled operator templates."""
from __future__ import annotations

import re
from pathlib import Path

from ..util import CIError
from .plan import DagSpec

TEMPLATES = Path(__file__).parent / "templates"
TEMPLATE_FILES = {
    "gke": "template_dbt_project_dag_gke.py",
    "k8s": "template_dbt_project_dag_k8s.py",
    "api": "template_dbt_project_dag_api_server.py",
    "bash": "template_dbt_project_dag_bash.py",
}


def render(spec: DagSpec, version: str, job_id: str = "") -> str:
    template = TEMPLATE_FILES.get(spec.operator)
    if template is None:
        raise CIError(f"unsupported OPERATOR {spec.operator!r} for DAG {spec.dag_id} (expected {', '.join(TEMPLATE_FILES)})")
    text = (TEMPLATES / template).read_text().replace("AIRFLOW_VARS_SECRETS", spec.key)
    replacement = f'app_version = "v.{version}"'
    if job_id:
        replacement += f'\ncd_cd_job_id = "{job_id}"'
    return re.sub(r'app_version\s*=\s*".*"', lambda _: replacement, text, count=1)

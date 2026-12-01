"""BigQuery client for the FinOps statistics.

Authenticates with the DBT_DEPLOY service-account key mounted from
``data-warehouse-bigquery-secrets`` and impersonates the dbt service account
(``BQ_AUDIT_DBT_SA_EMAIL``), the same identity the monitoring dbt job runs as.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import threading
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.config import settings

logger = logging.getLogger("control_plane.stats.finops")

_SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]
_client = None
_client_lock = threading.Lock()


class FinopsNotConfigured(RuntimeError):
    pass


def finops_available() -> bool:
    return settings.platform_dwh == "bigquery" and bool(settings.bq_audit_enabled)


def billing_export_enabled() -> bool:
    return bool(settings.bq_audit_billing_export_enabled)


def _service_account_info() -> dict[str, Any]:
    secret_file = Path(settings.bq_secrets_dir) / "DBT_DEPLOY_GCP_SA_SECRET"
    if secret_file.is_file():
        raw = secret_file.read_bytes().strip()
    elif settings.bq_sa_secret_b64:
        raw = settings.bq_sa_secret_b64.get_secret_value().encode()
    else:
        raise FinopsNotConfigured("no BigQuery service-account key mounted")
    try:
        return json.loads(base64.b64decode(raw, validate=True))
    except ValueError:
        return json.loads(raw)


def _build_client():
    from google.auth import impersonated_credentials
    from google.cloud import bigquery
    from google.oauth2 import service_account

    project = settings.bq_audit_warehouse_project or settings.bq_project_id
    if not project:
        raise FinopsNotConfigured("BQ_AUDIT_WAREHOUSE_PROJECT is not set")
    creds = service_account.Credentials.from_service_account_info(_service_account_info(), scopes=_SCOPES)
    if settings.bq_audit_dbt_sa_email:
        creds = impersonated_credentials.Credentials(
            source_credentials=creds,
            target_principal=settings.bq_audit_dbt_sa_email,
            target_scopes=_SCOPES,
        )
    location = settings.bq_audit_warehouse_dataset_region or settings.bq_region
    return bigquery.Client(project=project, credentials=creds, location=location)


def get_client():
    global _client
    with _client_lock:
        if _client is None:
            _client = _build_client()
        return _client


def reset_client() -> None:
    global _client
    with _client_lock:
        _client = None


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


async def run_query(sql: str, params: list[Any] | None = None, *, max_rows: int = 5000) -> list[dict[str, Any]]:
    """Run a parameterised query and return JSON-safe rows."""
    from google.cloud import bigquery

    def _sync() -> list[dict[str, Any]]:
        job = get_client().query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params or []))
        return [_jsonable(dict(row)) for row in job.result(max_results=max_rows)]

    return await asyncio.to_thread(_sync)

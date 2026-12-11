"""Send dbt run/test/build results (assertion results and model run history) to DataHub."""
from __future__ import annotations

import logging
import os
from typing import Mapping, Optional

log = logging.getLogger(__name__)

RESULT_COMMANDS = ("run", "test", "build")
DATAHUB_PLATFORMS = {"motherduck": "duckdb"}


def _enabled(env: Mapping[str, str]) -> bool:
    return str(env.get("DATAHUB_ENABLED", "")).strip().lower() == "true"


def build_recipe(target_dir: str, env: Mapping[str, str]) -> dict:
    project = env.get("DBT_PROJECT_NAME") or "dbt"
    platform = (env.get("DATA_WAREHOUSE_PLATFORM") or "bigquery").lower()
    sink = {"server": env["DATAHUB_GMS_URL"]}
    if env.get("DATAHUB_GMS_TOKEN"):
        sink["token"] = env["DATAHUB_GMS_TOKEN"]
    return {
        "pipeline_name": f"dbt-results-{project}",
        "source": {
            "type": "dbt",
            "config": {
                "manifest_path": os.path.join(target_dir, "manifest.json"),
                "run_results_paths": [os.path.join(target_dir, "run_results.json")],
                "target_platform": DATAHUB_PLATFORMS.get(platform, platform),
                "env": env.get("DATAHUB_ENV") or "PROD",
                "convert_column_urns_to_lowercase": True,
                "entities_enabled": {
                    "models": "NO",
                    "sources": "NO",
                    "seeds": "NO",
                    "snapshots": "NO",
                    "test_definitions": "NO",
                    "exposures": "NO",
                    "semantic_models": "NO",
                    "queries": "NO",
                    "catalog_stats": "NO",
                    "test_results": "YES",
                    "model_performance": "YES",
                },
            },
        },
        "sink": {"type": "datahub-rest", "config": sink},
    }


def send_dbt_results(command: str, target_dir: str, env: Mapping[str, str],
                     logger: Optional[logging.Logger] = None) -> bool:
    """Ingest ``run_results.json`` from ``target_dir``. Never raises; returns True on success."""
    logger = logger or log
    if command not in RESULT_COMMANDS or not _enabled(env):
        return False
    if not env.get("DATAHUB_GMS_URL"):
        logger.warning("DataHub results skipped: DATAHUB_GMS_URL is not set")
        return False
    for name in ("manifest.json", "run_results.json"):
        if not os.path.isfile(os.path.join(target_dir, name)):
            logger.warning("DataHub results skipped: %s not found in %s", name, target_dir)
            return False
    try:
        from datahub.ingestion.run.pipeline import Pipeline
    except ImportError:
        logger.warning("DataHub results skipped: acryl-datahub[dbt] is not installed")
        return False
    try:
        pipeline = Pipeline.create(build_recipe(target_dir, env))
        pipeline.run()
        failures = pipeline.source.get_report().failures or pipeline.sink.get_report().failures
        if failures:
            logger.warning("DataHub results for dbt %s finished with failures: %s", command, failures)
            return False
        logger.info("DataHub results for dbt %s sent", command)
        return True
    except Exception as exc:
        logger.warning("DataHub results for dbt %s failed: %s", command, exc)
        return False

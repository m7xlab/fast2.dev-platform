"""Push one dbt project's models into Superset as certified datasets."""
from __future__ import annotations

import json
import os

from ..project import Project
from ..util import BIError, info, require_env
from .client import SupersetClient
from .tables import databases_and_schemas, tables_from_manifest


def sync(project: Project) -> None:
    creds = require_env("SUPERSET_BASE_URL", "SUPERSET_USER", "SUPERSET_USER_PASSWORD")
    dwh = os.environ.get("DATA_WAREHOUSE_PLATFORM", "").lower()
    if dwh == "snowflake":
        project.export_snowflake_from_profile()
    elif dwh == "motherduck":
        project.export_motherduck_from_profile()
    project.run_empty()
    project.docs_generate()

    manifest = project.manifest()
    try:
        database_name, schemas = databases_and_schemas(manifest)
    except ValueError as exc:
        raise BIError(str(exc)) from exc
    tables = tables_from_manifest(manifest)
    if not tables:
        raise BIError("no tables found in the dbt manifest")

    location = str(project.target_config().get("location") or "").strip() or None
    client = SupersetClient(
        creds["SUPERSET_BASE_URL"],
        creds["SUPERSET_USER"],
        creds["SUPERSET_USER_PASSWORD"],
        location=location,
    )
    client.login()
    db_id = client.ensure_database(database_name)
    client.ensure_role(database_name, db_id)

    for schema in sorted(schemas):
        info(f"syncing schema {schema}")
        for key, table in tables.items():
            if table["schema"] != schema:
                continue
            try:
                dataset_id = client.ensure_dataset(db_id, table["schema"], table["name"])
            except BIError as exc:
                # Empty-run BI sync can see models in the manifest that are not
                # present in the warehouse yet (e.g. snapshots); skip those.
                if "could not be found" in str(exc).lower() or "(422)" in str(exc):
                    from ..util import warn
                    warn(f"skipping missing table {key}: {exc}")
                    continue
                raise
            if dataset_id:
                client.update_dataset(dataset_id, {
                    "description": table["description"],
                    "extra": json.dumps({"certification": {"details": "This table is produced by dbt"}}),
                    "owners": [1],
                })
        client.cleanup_test(db_id, schema)
    info(f"Superset sync finished ({len(tables)} tables)")

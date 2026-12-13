"""Create/update the Metabase warehouse connection, then run dbt-metabase models."""
from __future__ import annotations

import os

from ..project import Project
from ..superset.tables import tables_from_manifest
from ..util import info, require_env, run
from .client import MetabaseClient
from .warehouse import connection_name


def schemas_from_manifest(manifest: dict) -> list[str]:
    schemas = sorted({t["schema"] for t in tables_from_manifest(manifest).values() if t["schema"]})
    return schemas


def sync(project: Project) -> None:
    creds = require_env("METABASE_URL", "METABASE_API_KEY")
    dwh = os.environ.get("DATA_WAREHOUSE_PLATFORM", "").lower()
    if dwh == "snowflake":
        project.export_snowflake_from_profile()
    elif dwh == "motherduck":
        project.export_motherduck_from_profile()
    project.run_empty()
    project.docs_generate()

    schemas = schemas_from_manifest(project.manifest())
    name = connection_name(
        project.dbt_project_name(),
        os.environ.get("GIT_BRANCH", "main"),
        project.is_test_target(),
    )
    os.environ["DBT_FULL_NAME"] = name
    info(f"Metabase connection {name} schemas={schemas}")

    client = MetabaseClient(creds["METABASE_URL"], creds["METABASE_API_KEY"])
    db_id = client.upsert(name, schemas)
    run(
        [
            "dbt-metabase",
            "models",
            "--manifest-path",
            str(project.target_path() / "manifest.json"),
            "--metabase-url",
            creds["METABASE_URL"],
            "--metabase-api-key",
            creds["METABASE_API_KEY"],
            "--metabase-database",
            name,
            "--include-schemas",
            ",".join(schemas),
            "--skip-sources",
        ],
        cwd=project.path,
    )
    if dwh == "motherduck" and not project.is_test_target():
        client.hide_other_schemas(db_id, schemas)
    if project.is_test_target():
        info("test target: removing the temporary Metabase connection")
        client.delete(name)

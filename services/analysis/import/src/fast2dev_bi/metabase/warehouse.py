"""Metabase `details` payloads per warehouse."""
from __future__ import annotations

import json
import os
from typing import Any

from ..util import BIError, decode_json_secret
from ..warehouse import analysis_sa_raw, platform


def connection_name(project_name: str, branch: str, test_target: bool) -> str:
    base = project_name.lower()
    if test_target:
        return f"{base}_{branch.lower()}"
    return base


def details(datasets: list[str]) -> dict[str, Any]:
    dwh = platform()
    joined = ",".join(datasets)
    if dwh == "bigquery":
        project_id = os.getenv("PROJECT_ID") or os.getenv("GCP_PROJECT_NAME")
        if not project_id:
            raise BIError("PROJECT_ID or GCP_PROJECT_NAME is required for BigQuery")
        return {
            "engine": "bigquery-cloud-sdk",
            "details": {
                "project-id": project_id,
                "service-account-json": json.dumps(decode_json_secret(analysis_sa_raw())),
                "dataset-filters-type": "inclusion",
                "dataset-filters-patterns": joined,
            },
        }
    if dwh == "snowflake":
        required = {
            "SNOWFLAKE_ACCOUNT": os.getenv("SNOWFLAKE_ACCOUNT"),
            "SNOWFLAKE_USER": os.getenv("SNOWFLAKE_USER"),
            "SNOWFLAKE_WAREHOUSE": os.getenv("SNOWFLAKE_WAREHOUSE"),
            "SNOWFLAKE_ROLE": os.getenv("SNOWFLAKE_ROLE"),
        }
        missing = [k for k, v in required.items() if not v]
        if missing:
            raise BIError("missing required Snowflake environment variables: " + ", ".join(missing))
        return {
            "engine": "snowflake",
            "details": {
                "account": required["SNOWFLAKE_ACCOUNT"],
                "user": required["SNOWFLAKE_USER"],
                "warehouse": required["SNOWFLAKE_WAREHOUSE"],
                "role": required["SNOWFLAKE_ROLE"],
                "private-key-path": os.getenv("SNOWFLAKE_PRIVATE_KEY_PATH") or "/snowsql/secrets/rsa_key.p8",
                "private-key-passphrase": os.getenv("SNOWSQL_PRIVATE_KEY_PASSPHRASE") or os.getenv("SNOWFLAKE_PASSPHRASE") or "",
                "schema-filters-type": "inclusion",
                "schema-filters-patterns": joined,
            },
        }
    if dwh == "redshift":
        host = os.getenv("REDSHIFT_HOST")
        user = os.getenv("REDSHIFT_USER")
        password = os.getenv("REDSHIFT_PASSWORD")
        db_name = os.getenv("REDSHIFT_DATABASE")
        if not all([host, user, password, db_name]):
            raise BIError("missing required Redshift environment variables")
        return {
            "engine": "redshift",
            "details": {
                "host": host,
                "port": os.getenv("REDSHIFT_PORT", "5439"),
                "dbname": db_name,
                "user": user,
                "password": password,
                "schema-filters-type": "inclusion",
                "schema-filters-patterns": joined,
            },
        }
    if dwh == "fabric":
        server = os.getenv("FABRIC_SERVER")
        user = os.getenv("FABRIC_USER")
        password = os.getenv("FABRIC_PASSWORD")
        db_name = os.getenv("FABRIC_DATABASE")
        if not all([server, user, password, db_name]):
            raise BIError("missing required Fabric environment variables")
        return {
            "engine": "mssql",
            "details": {
                "host": server,
                "port": os.getenv("FABRIC_PORT", "1433"),
                "dbname": db_name,
                "user": user,
                "password": password,
                "authentication": os.getenv("FABRIC_AUTHENTICATION", "SQL Server Authentication"),
                "schema-filters-type": "inclusion",
                "schema-filters-patterns": joined,
            },
        }
    if dwh == "motherduck":
        required = {
            "MOTHERDUCK_TOKEN": os.getenv("MOTHERDUCK_TOKEN"),
            "MOTHERDUCK_DATABASE": os.getenv("MOTHERDUCK_DATABASE"),
        }
        missing = [k for k, v in required.items() if not v]
        if missing:
            raise BIError("missing required MotherDuck environment variables: " + ", ".join(missing))
        return {
            "engine": "duckdb",
            "details": {
                "database_file": f"md:{required['MOTHERDUCK_DATABASE']}",
                "motherduck_token": required["MOTHERDUCK_TOKEN"],
            },
        }
    raise BIError(f"unsupported warehouse type: {dwh}")

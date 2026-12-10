"""SQLAlchemy URIs Superset uses for the warehouse connection."""
from __future__ import annotations

import json
import os
import urllib.parse
from typing import Any

from ..util import BIError, decode_json_secret
from ..warehouse import analysis_sa_raw, platform


def connection_payload(database_name: str, *, location: str | None = None) -> dict[str, Any]:
    dwh = platform()
    if dwh == "bigquery":
        # Prefer the project from the dbt manifest (database_name); fall back to env.
        project_id = (database_name or "").strip() or os.getenv("GCP_PROJECT_NAME") or ""
        if not project_id:
            raise BIError("BigQuery project is required (manifest database or GCP_PROJECT_NAME)")
        sa_info = decode_json_secret(analysis_sa_raw())
        loc = (location or os.getenv("BIGQUERY_LOCATION") or os.getenv("GCP_LOCATION") or "").strip()
        engine_params: dict[str, Any] = {"credentials_info": sa_info}
        if loc:
            engine_params["location"] = loc
        return {
            "sqlalchemy_uri": f"bigquery://{project_id}/",
            "engine": "bigquery",
            "configuration_method": "sqlalchemy_form",
            "extra": json.dumps({"engine_params": engine_params}),
        }
    if dwh == "snowflake":
        account = _snowflake_account(os.getenv("SNOWFLAKE_ACCOUNT") or "")
        user = os.getenv("SNOWFLAKE_USER") or ""
        warehouse = os.getenv("SNOWFLAKE_WAREHOUSE") or ""
        role = os.getenv("SNOWFLAKE_ROLE") or ""
        missing = [n for n, v in {
            "SNOWFLAKE_ACCOUNT": account,
            "SNOWFLAKE_USER": user,
            "SNOWFLAKE_WAREHOUSE": warehouse,
            "SNOWFLAKE_ROLE": role,
        }.items() if not v]
        if missing:
            raise BIError("missing required Snowflake environment variables: " + ", ".join(missing))
        use_key = os.getenv("SNOWFLAKE_SSH_AUTHENTICATION", "false").lower() == "true" or bool(os.getenv("SNOWFLAKE_PRIVATE_KEY"))
        if use_key:
            key_path = os.getenv("SNOWFLAKE_PRIVATE_KEY_PATH") or "/snowsql/secrets/rsa_key.p8"
            passphrase = os.getenv("SNOWSQL_PRIVATE_KEY_PASSPHRASE") or os.getenv("SNOWFLAKE_PASSPHRASE") or ""
            uri = (
                f"snowflake://{user}@{account}/{database_name}"
                f"?warehouse={warehouse}&role={role}&authenticator=snowflake_jwt"
                f"&private_key_file={key_path}&private_key_passphrase={urllib.parse.quote(passphrase, safe='')}"
            )
        else:
            password = os.getenv("SNOWFLAKE_PASSWORD")
            if not password:
                raise BIError("SNOWFLAKE_PASSWORD is required when not using key authentication")
            uri = (
                f"snowflake://{user}:{urllib.parse.quote(password, safe='')}@{account}/{database_name}"
                f"?warehouse={warehouse}&role={role}"
            )
        return {"sqlalchemy_uri": uri, "engine": "snowflake", "configuration_method": "sqlalchemy_form"}
    if dwh == "redshift":
        host = os.getenv("REDSHIFT_HOST")
        port = os.getenv("REDSHIFT_PORT", "5439")
        user = os.getenv("REDSHIFT_USER")
        password = os.getenv("REDSHIFT_PASSWORD")
        db_name = os.getenv("REDSHIFT_DATABASE", database_name)
        if not all([host, user, password, db_name]):
            raise BIError("missing required Redshift environment variables")
        return {
            "sqlalchemy_uri": f"redshift+psycopg2://{user}:{urllib.parse.quote(password or '', safe='')}@{host}:{port}/{db_name}",
            "engine": "redshift",
            "configuration_method": "sqlalchemy_form",
        }
    if dwh == "fabric":
        server = os.getenv("FABRIC_SERVER")
        port = os.getenv("FABRIC_PORT", "1433")
        user = os.getenv("FABRIC_USER")
        password = os.getenv("FABRIC_PASSWORD")
        db_name = os.getenv("FABRIC_DATABASE", database_name)
        if not all([server, user, password, db_name]):
            raise BIError("missing required Fabric environment variables")
        auth = os.getenv("FABRIC_AUTHENTICATION", "SQL Server Authentication")
        extra = "trusted_connection=yes" if auth.lower() == "windows authentication" else ""
        return {
            "sqlalchemy_uri": f"mssql+pymssql://{user}:{urllib.parse.quote(password or '', safe='')}@{server}:{port}/{db_name}?{extra}",
            "engine": "mssql",
            "configuration_method": "sqlalchemy_form",
        }
    if dwh == "motherduck":
        token = os.getenv("MOTHERDUCK_TOKEN")
        db_name = (database_name or "").strip() or os.getenv("MOTHERDUCK_DATABASE")
        missing = [n for n, v in {"MOTHERDUCK_TOKEN": token, "MOTHERDUCK_DATABASE": db_name}.items() if not v]
        if missing:
            raise BIError("missing required MotherDuck environment variables: " + ", ".join(missing))
        return {
            "sqlalchemy_uri": f"duckdb:///md:{db_name}?motherduck_token={urllib.parse.quote(token or '', safe='')}",
            "engine": "motherduck",
            "configuration_method": "sqlalchemy_form",
        }
    raise BIError(f"unsupported warehouse type: {dwh}")


def _snowflake_account(account: str) -> str:
    account = account.strip()
    for prefix in ("https://", "http://"):
        if account.startswith(prefix):
            account = account[len(prefix):]
    suffix = ".snowflakecomputing.com"
    if account.endswith(suffix):
        account = account[: -len(suffix)]
    return account

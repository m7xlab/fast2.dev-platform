"""Source and sink registries for streaming pipelines.

Each source/sink is one entry: the form fields the wizard shows and a builder
that turns a stored pipeline into the SeaTunnel plugin block. Adding a database
or a warehouse is adding an entry here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from app.config import settings

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,127}$")
_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?$")
OPERATION_COLUMN = "cdc_operation"
JOB_RETRY_TIMES = 100000
JOB_RETRY_INTERVAL_SECONDS = 30
CHECKPOINT_TIMEOUT_MS = 600000
SNAPSHOT_SPLIT_SIZE = 100000
SNAPSHOT_FETCH_SIZE = 5000
_SLOT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_BQ_PROJECT = re.compile(r"^[a-z][a-z0-9\-]{4,28}[a-z0-9]$")
_BQ_DATASET = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,1023}$")
STARTUP_MODES = ("initial", "latest")
WRITE_MODES = ("append", "upsert")


class InvalidPipeline(ValueError):
    pass


def _ident(value: Any, what: str) -> str:
    text = str(value or "").strip()
    if not _IDENT.match(text):
        raise InvalidPipeline(f"{what} '{text[:60]}' is not a valid identifier")
    return text


def _host(value: Any) -> str:
    text = str(value or "").strip()
    if not _HOST.match(text):
        raise InvalidPipeline("host is not a valid hostname or address")
    return text


def _port(value: Any, default: int) -> int:
    try:
        port = int(value or default)
    except (TypeError, ValueError) as exc:
        raise InvalidPipeline("port must be a number") from exc
    if not 1 <= port <= 65535:
        raise InvalidPipeline("port must be between 1 and 65535")
    return port


@dataclass(frozen=True)
class SourceType:
    key: str
    label: str
    plugin: str
    default_port: int
    has_schema: bool
    default_schema: str | None
    requirements: tuple[str, ...]
    jdbc_url: Callable[[str, int, str], str]
    extra: Callable[[dict[str, Any], str], dict[str, Any]] = field(default=lambda _cfg, _name: {})

    def describe(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "default_port": self.default_port,
            "has_schema": self.has_schema,
            "default_schema": self.default_schema,
            "requirements": list(self.requirements),
        }


def _postgres_extra(cfg: dict[str, Any], _name: str) -> dict[str, Any]:
    slot = str(cfg.get("slot_name") or "").strip()
    if not slot:
        raise InvalidPipeline("enter the replication slot name")
    if not _SLOT.match(slot):
        raise InvalidPipeline("replication slot name must be lowercase letters, digits and underscores (max 63)")
    publication = str(cfg.get("publication_name") or "").strip()
    if not publication:
        raise InvalidPipeline("enter the publication name")
    if not _SLOT.match(publication):
        raise InvalidPipeline("publication name must be lowercase letters, digits and underscores (max 63)")
    return {
        "slot.name": slot,
        "decoding.plugin.name": "pgoutput",
        "debezium": {"publication.name": publication, "publication.autocreate.mode": "disabled"},
    }


def _mysql_extra(cfg: dict[str, Any], _name: str) -> dict[str, Any]:
    server_id = str(cfg.get("server_id") or "").strip()
    if server_id and not re.match(r"^\d{1,10}(-\d{1,10})?$", server_id):
        raise InvalidPipeline("server id must be a number or a range such as 5400-5404")
    return {"server-id": server_id} if server_id else {}


SOURCES: dict[str, SourceType] = {
    s.key: s
    for s in (
        SourceType(
            key="postgresql",
            label="PostgreSQL",
            plugin="Postgres-CDC",
            default_port=5432,
            has_schema=True,
            default_schema="public",
            requirements=(
                "wal_level = logical on the server",
                "A user with REPLICATION and SELECT on the chosen tables (data_replication)",
                "A publication (pgoutput) that covers the chosen tables, and a replication slot name used by this pipeline only",
            ),
            jdbc_url=lambda host, port, db: f"jdbc:postgresql://{host}:{port}/{db}",
            extra=_postgres_extra,
        ),
        SourceType(
            key="mysql",
            label="MySQL",
            plugin="MySQL-CDC",
            default_port=3306,
            has_schema=False,
            default_schema=None,
            requirements=(
                "Binary log enabled with binlog_format = ROW and binlog_row_image = FULL",
                "A user with SELECT, RELOAD, SHOW DATABASES, REPLICATION SLAVE and REPLICATION CLIENT",
            ),
            jdbc_url=lambda host, port, db: f"jdbc:mysql://{host}:{port}/{db}",
            extra=_mysql_extra,
        ),
        SourceType(
            key="mssql",
            label="SQL Server",
            plugin="SqlServer-CDC",
            default_port=1433,
            has_schema=True,
            default_schema="dbo",
            requirements=(
                "CDC enabled on the database (sys.sp_cdc_enable_db) and on every chosen table (sys.sp_cdc_enable_table)",
                "SQL Server Agent running",
                "A user with SELECT on the tables and on the cdc schema",
            ),
            jdbc_url=lambda host, port, db: f"jdbc:sqlserver://{host}:{port};databaseName={db};encrypt=true;trustServerCertificate=true",
        ),
    )
}


def normalize_source(source_type: str, cfg: dict[str, Any], name: str) -> dict[str, Any]:
    """Validate the non-secret source settings and return the stored shape."""
    src = SOURCES.get(source_type)
    if src is None:
        raise InvalidPipeline(f"unsupported source type '{source_type}'")
    database = _ident(cfg.get("database"), "database")
    tables_raw = cfg.get("tables") or []
    if not isinstance(tables_raw, list) or not tables_raw:
        raise InvalidPipeline("choose at least one table")
    tables: list[str] = []
    for item in tables_raw:
        parts = str(item or "").strip().split(".")
        if src.has_schema:
            if len(parts) == 1:
                parts = [src.default_schema or "", parts[0]]
            if len(parts) != 2:
                raise InvalidPipeline(f"table '{str(item)[:80]}' must be schema.table")
        elif len(parts) != 1:
            raise InvalidPipeline(f"table '{str(item)[:80]}' must be a table name without a schema")
        tables.append(".".join(_ident(p, "table") for p in parts))
    startup = str(cfg.get("startup_mode") or "initial")
    if startup not in STARTUP_MODES:
        raise InvalidPipeline(f"startup mode must be one of {', '.join(STARTUP_MODES)}")
    out: dict[str, Any] = {
        "host": _host(cfg.get("host")),
        "port": _port(cfg.get("port"), src.default_port),
        "database": database,
        "tables": sorted(set(tables)),
        "startup_mode": startup,
    }
    extra_keys = {"postgresql": ("slot_name", "publication_name"), "mysql": ("server_id",)}.get(source_type, ())
    for key in extra_keys:
        if cfg.get(key):
            out[key] = str(cfg[key]).strip()
    extra = src.extra(out, name)
    if source_type == "postgresql":
        out["slot_name"] = extra["slot.name"]
        out["publication_name"] = extra["debezium"]["publication.name"]
    return out


def build_source(source_type: str, cfg: dict[str, Any], credentials: dict[str, str], name: str) -> dict[str, Any]:
    src = SOURCES[source_type]
    database = cfg["database"]
    return {
        "plugin_name": src.plugin,
        "plugin_output": "cdc",
        "base-url": src.jdbc_url(cfg["host"], cfg["port"], database),
        "username": credentials["username"],
        "password": credentials["password"],
        "database-names": [database],
        "table-names": [f"{database}.{t}" for t in cfg["tables"]],
        "startup.mode": cfg.get("startup_mode", "initial"),
        "snapshot.split.size": SNAPSHOT_SPLIT_SIZE,
        "snapshot.fetch.size": SNAPSHOT_FETCH_SIZE,
        **src.extra(cfg, name),
    }


@dataclass(frozen=True)
class SinkType:
    key: str
    label: str
    normalize: Callable[[dict[str, Any]], dict[str, Any]]
    build: Callable[[dict[str, Any]], dict[str, Any]]
    describe: Callable[[], dict[str, Any]]


def _bigquery_normalize(cfg: dict[str, Any]) -> dict[str, Any]:
    project = str(cfg.get("project") or settings.bq_project_id or "").strip()
    if not _BQ_PROJECT.match(project):
        raise InvalidPipeline("BigQuery project id is not valid")
    dataset = str(cfg.get("dataset") or settings.streaming_default_dataset).strip()
    if not _BQ_DATASET.match(dataset):
        raise InvalidPipeline("BigQuery dataset may contain only letters, digits and underscores")
    prefix = str(cfg.get("table_prefix") or "").strip()
    if prefix and not re.match(r"^[A-Za-z0-9_]{1,64}$", prefix):
        raise InvalidPipeline("table prefix may contain only letters, digits and underscores")
    mode = str(cfg.get("write_mode") or "append")
    if mode not in WRITE_MODES:
        raise InvalidPipeline(f"write mode must be one of {', '.join(WRITE_MODES)}")
    return {"project": project, "dataset": dataset, "table_prefix": prefix, "write_mode": mode}


def _bigquery_build(cfg: dict[str, Any]) -> dict[str, Any]:
    upsert = cfg.get("write_mode") == "upsert"
    location = (settings.bq_audit_warehouse_dataset_region or "").strip()
    return {
        "plugin_name": "BigQuery",
        "plugin_input": ["cdc"],
        "project_id": cfg["project"],
        "dataset_id": f"{cfg['dataset']}_${{schema_name}}" if cfg.get("dataset_per_schema") else cfg["dataset"],
        "table_id": f"{cfg.get('table_prefix') or ''}${{table_name}}",
        "service_account_key_path": settings.streaming_sink_key_path,
        "write_mode": "streaming" if upsert else "batch",
        "schema_save_mode": "ERROR_WHEN_SCHEMA_NOT_EXIST" if upsert else "CREATE_SCHEMA_WHEN_NOT_EXIST",
        "data_save_mode": "APPEND_DATA",
        **({"dataset_location": location} if location else {}),
    }


def _bigquery_describe() -> dict[str, Any]:
    return {
        "key": "bigquery",
        "label": "BigQuery",
        "project": settings.bq_project_id or "",
        "default_dataset": settings.streaming_default_dataset,
        "write_modes": [
            {
                "key": "append",
                "label": "Append changes",
                "hint": "Every insert, update and delete is appended as a row, with the change type in the cdc_operation column. Tables are created automatically.",
            },
            {
                "key": "upsert",
                "label": "Mirror (upsert)",
                "hint": "Target tables mirror the source. Each table must already exist in BigQuery with a PRIMARY KEY ... NOT ENFORCED.",
            },
        ],
    }


_MD_DATABASE = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-]{0,62}$")
MOTHERDUCK_DRIVER = "org.duckdb.DuckDBDriver"
MOTHERDUCK_BATCH_SIZE = 10000


def _motherduck_normalize(cfg: dict[str, Any]) -> dict[str, Any]:
    database = str(cfg.get("project") or settings.motherduck_database or "").strip()
    if not _MD_DATABASE.match(database):
        raise InvalidPipeline("MotherDuck database is not set or not valid")
    schema = str(cfg.get("dataset") or settings.streaming_default_dataset).strip()
    if not _IDENT.match(schema):
        raise InvalidPipeline("MotherDuck schema may contain only letters, digits and underscores")
    prefix = str(cfg.get("table_prefix") or "").strip()
    if prefix and not re.match(r"^[A-Za-z0-9_]{1,64}$", prefix):
        raise InvalidPipeline("table prefix may contain only letters, digits and underscores")
    if str(cfg.get("write_mode") or "append") != "append":
        raise InvalidPipeline("MotherDuck pipelines append every change; mirror (upsert) is not supported")
    return {"project": database, "dataset": schema, "table_prefix": prefix, "write_mode": "append"}


def _motherduck_build(cfg: dict[str, Any]) -> dict[str, Any]:
    schema = f"{cfg['dataset']}_${{schema_name}}" if cfg.get("dataset_per_schema") else cfg["dataset"]
    return {
        "plugin_name": "Jdbc",
        "plugin_input": ["cdc"],
        "url": f"jdbc:duckdb:md:{cfg['project']}",
        "driver": MOTHERDUCK_DRIVER,
        # SeaTunnel's DuckDB catalog connects as user "duckdb" with an empty password; DuckDB
        # refuses a second connection to the same database with different settings.
        "user": "duckdb",
        "password": "",
        "database": cfg["project"],
        "table": f"{schema}.{cfg.get('table_prefix') or ''}${{table_name}}",
        "generate_sink_sql": True,
        "enable_upsert": False,
        "create_index": False,
        "batch_size": MOTHERDUCK_BATCH_SIZE,
        "schema_save_mode": "CREATE_SCHEMA_WHEN_NOT_EXIST",
        "data_save_mode": "APPEND_DATA",
    }


def _motherduck_describe() -> dict[str, Any]:
    return {
        "key": "motherduck",
        "label": "MotherDuck",
        "project": settings.motherduck_database or "",
        "project_label": "MotherDuck database",
        "dataset_label": "Schema",
        "default_dataset": settings.streaming_default_dataset,
        "write_modes": [
            {
                "key": "append",
                "label": "Append changes",
                "hint": "Every insert, update and delete is appended as a row, with the change type in the cdc_operation column. Schemas and tables are created automatically.",
            },
        ],
    }


SINKS: dict[str, SinkType] = {
    "bigquery": SinkType("bigquery", "BigQuery", _bigquery_normalize, _bigquery_build, _bigquery_describe),
    "motherduck": SinkType("motherduck", "MotherDuck", _motherduck_normalize, _motherduck_build, _motherduck_describe),
}


def target_schemas(sink: dict[str, Any], tables: list[str]) -> list[str]:
    """Warehouse schemas (datasets) a pipeline writes to."""
    if sink.get("dataset_per_schema"):
        return sorted({f"{sink['dataset']}_{table.split('.')[0]}" for table in tables})
    return [sink["dataset"]]


def sink_for_warehouse() -> SinkType | None:
    return SINKS.get(settings.platform_dwh)


def build_job(
    *,
    name: str,
    source_type: str,
    source: dict[str, Any],
    sink_type: str,
    sink: dict[str, Any],
    credentials: dict[str, str],
    checkpoint_interval_ms: int = 30000,
) -> dict[str, Any]:
    if not credentials.get("username") or not credentials.get("password"):
        raise InvalidPipeline("source credentials are incomplete")
    sink_plugin = SINKS[sink_type].build(sink)
    transforms: list[dict[str, Any]] = []
    if sink.get("write_mode") != "upsert":
        transforms = [
            {
                "plugin_name": "FilterRowKind",
                "plugin_input": ["cdc"],
                "plugin_output": "cdc_changes",
                "exclude_kinds": ["UPDATE_BEFORE"],
            },
            {
                "plugin_name": "RowKindExtractor",
                "plugin_input": ["cdc_changes"],
                "plugin_output": "cdc_rows",
                "custom_field_name": OPERATION_COLUMN,
                "transform_type": "FULL",
            },
        ]
        sink_plugin = {**sink_plugin, "plugin_input": ["cdc_rows"]}
    return {
        "env": {
            "job.name": name,
            "job.mode": "STREAMING",
            "parallelism": 1,
            "checkpoint.interval": checkpoint_interval_ms,
            "checkpoint.timeout": CHECKPOINT_TIMEOUT_MS,
            "job.retry.times": JOB_RETRY_TIMES,
            "job.retry.interval.seconds": JOB_RETRY_INTERVAL_SECONDS,
            "engine.observability.enabled": True,
        },
        "source": [build_source(source_type, source, credentials, name)],
        "transform": transforms,
        "sink": [sink_plugin],
    }

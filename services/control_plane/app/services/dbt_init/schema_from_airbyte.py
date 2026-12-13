"""Airbyte → dbt staging models (v2 only).

Library port of the removed legacy dbt-init ``create_yml_schema.py`` script.

Fast2.Dev decision: Airbyte v2 (typed) tables only — no v1 / raw ``_airbyte_*`` path.
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

from app.services.dbt_init import airbyte as airbyte_client

logger = logging.getLogger("control_plane.dbt_init.schema_from_airbyte")

_TEMPLATE_PATH = Path(__file__).parent / "templates" / "airbyte_model_template.sql"


def convert_value_to_system_standard(val: str) -> str:
    if not isinstance(val, str):
        raise ValueError("Input must be a string")
    new_val = re.sub("(.)([A-Z][a-z]+)", r"\1_\2", val)
    new_val = re.sub(r"\s", "_", new_val)
    new_val = re.sub(r"_+", "_", new_val)
    new_val = re.sub(r"\b_+", "", new_val)
    new_val = re.sub(r"\.", "_", new_val)
    new_val = re.sub("([a-z0-9])([A-Z])", r"\1_\2", new_val)
    return new_val.lower()


def quote_value_with_dot(val: str, warehouse: str) -> str:
    if not isinstance(val, str):
        raise ValueError("Input must be a string")
    if warehouse == "snowflake":
        return ":".join(f"{part}" for part in val.split("."))
    if warehouse == "redshift":
        if "." in val:
            json_column, json_key = val.split(".", 1)
            return f"json_extract_path_text(json_serialize({json_column}), '{json_key}')"
        return val
    if warehouse == "motherduck":
        if "." in val:
            json_column, json_key = val.split(".", 1)
            return f"json_extract_string(\"{json_column}\", '$.{json_key}')"
        return f'"{val}"'
    return ".".join(f"`{part}`" for part in val.split("."))


# Airbyte JSON-schema / airbyte_type → DuckDB types as written by destination-motherduck.
DUCKDB_TYPES = {
    "string": "varchar",
    "number": "decimal(38,9)",
    "integer": "bigint",
    "boolean": "boolean",
    "timestamp_with_timezone": "timestamp",
    "timestamp_without_timezone": "timestamp",
    "time_with_timezone": "time",
    "time_without_timezone": "time",
    "date": "date",
    "object": "json",
    "array": "json",
}

# Column names that usually carry personal data; MotherDuck staging stubs leave them out.
PERSONAL_DATA_RE = re.compile(
    r"(^|_)(lat|latitude|lon|lng|longitude|geo|geolocation|email|e_mail|phone|mobile|"
    r"password|passwd|pwd|secret|token|api_key|apikey|totp|ssn|iban|card_number|ip|ip_address|"
    r"address|street|postcode|postal_code|zip|zipcode|birth|birthday|birth_date|dob)($|_)"
)


def is_personal_data_column(name: str) -> bool:
    return bool(PERSONAL_DATA_RE.search(convert_value_to_system_standard(name)))


def type_convert(col: str, col_type: Any, warehouse: str = "bigquery", fmt: str | None = None) -> str:
    if isinstance(col_type, list):
        source_col_type = next((item for item in col_type if item), "string")
    else:
        source_col_type = col_type

    if warehouse == "motherduck":
        if fmt == "date":
            return "date"
        if fmt == "date-time" and source_col_type == "string":
            return "timestamp"
        return DUCKDB_TYPES.get(source_col_type or "string", "varchar")

    type_dict = {
        "number": "numeric",
        "timestamp_without_timezone": "timestamp",
        "timestamp_with_timezone": "timestamp",
        "object": "string",
        "boolean": "bool",
        "array": "array",
        "integer": "integer",
    }
    if isinstance(col, str) and "date" in col.lower():
        type_dict["string"] = "timestamp"
    if source_col_type in type_dict:
        return type_dict[source_col_type]
    return source_col_type or "string"


def delete_null_from_list(data: Any) -> Any:
    if isinstance(data, list):
        data_without_null = [x for x in data if x != "null"]
        if len(data_without_null) == 1:
            return data_without_null[0]
        return "string"
    return data


def _write_yml(yml_dict: dict, file_path: Path, file_name: str) -> None:
    file_path.mkdir(parents=True, exist_ok=True)
    with open(file_path / f"{file_name}.yml", "w", encoding="utf-8") as yaml_file:
        yaml.dump(yml_dict, yaml_file, default_flow_style=False, sort_keys=False)


def _create_model(
    project_dir: Path,
    warehouse: str,
    source_name: str,
    source_table_name: str,
    t_name: str,
    columns: list[tuple[str, str]],
    excluded: list[str] | None = None,
) -> None:
    """``columns`` are ``(source identifier, unique model alias)`` pairs."""
    if not _TEMPLATE_PATH.exists():
        raise FileNotFoundError(f"Template file '{_TEMPLATE_PATH}' not found.")
    file_data = _TEMPLATE_PATH.read_text(encoding="utf-8")

    if warehouse in ("snowflake", "redshift"):
        formatted_columns = ",\n               ".join(
            f"{quote_value_with_dot(c, warehouse)} as {alias}" for c, alias in columns
        )
    elif warehouse == "motherduck":
        formatted_columns = ",\n               ".join(
            f'{quote_value_with_dot(c, warehouse)} as "{alias}"' for c, alias in columns
        )
    else:
        formatted_columns = ",\n               ".join(
            f"{quote_value_with_dot(c, warehouse)} as `{alias}`" for c, alias in columns
        )

    file_data = (
        file_data.replace("__SOURCE_NAME__", source_name)
        .replace("__SOURCE_TABLE__", source_table_name)
        .replace("__FIELDS__", formatted_columns)
    )
    if excluded:
        file_data = (
            f"-- Left out as possible personal data: {', '.join(excluded)}.\n"
            "-- Select them explicitly if this model needs them.\n" + file_data
        )
    out = project_dir / "models" / "staging" / source_name / f"{t_name}.sql"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(file_data, encoding="utf-8")


def _add_source_column(
    col: list, col_name: str, col_type: Any, col_desc: str = "", warehouse: str = "bigquery", fmt: str | None = None
) -> None:
    col_type = delete_null_from_list(col_type)
    col.append(
        {
            "name": col_name,
            "data_type": type_convert(col_name, col_type, warehouse, fmt),
            "description": col_desc,
        }
    )


def _add_model_column(
    col: list, col_name: str, col_type: Any, col_desc: str = "", warehouse: str = "bigquery", fmt: str | None = None
) -> None:
    col_type = delete_null_from_list(col_type)
    col.append(
        {
            "name": convert_value_to_system_standard(col_name),
            "identifier": col_name,
            "data_type": type_convert(col_name, col_type, warehouse, fmt),
            "description": col_desc,
        }
    )


def _dedupe_model_column_names(model_columns: list[dict]) -> None:
    """Give every model column a unique name.

    A top-level column keeps its snake_case name. A flattened nested field
    whose name collides (``user.id`` vs a top-level ``user_id``) gets a
    double underscore (``user__id``), then a numeric suffix if needed.
    """
    taken: set[str] = set()
    for col in model_columns:
        if "." not in col["identifier"]:
            taken.add(col["name"])
    seen: set[str] = set()
    for col in model_columns:
        name = col["name"]
        nested = "." in col["identifier"]
        if (nested and name in taken) or name in seen:
            base = "__".join(
                convert_value_to_system_standard(part) for part in col["identifier"].split(".")
            )
            candidate, n = base, 2
            while candidate in taken or candidate in seen:
                candidate, n = f"{base}_{n}", n + 1
            name = candidate
        col["name"] = name
        seen.add(name)


def create_source_yml_dict(
    tb: dict, tb_name: str, prefix_with_tb_name: str, warehouse: str = "bigquery"
) -> tuple[dict, dict]:
    source_columns: list[dict] = []
    model_columns: list[dict] = []

    def add(col_name: str, col_type: Any, col_desc: str = "", fmt: str | None = None) -> None:
        _add_source_column(source_columns, col_name, col_type, col_desc, warehouse, fmt)
        _add_model_column(model_columns, col_name, col_type, col_desc, warehouse, fmt)

    json_schema = tb.get("stream", {}).get("jsonSchema", {})
    properties = json_schema.get("properties", {}) or {}

    def handle_object(path_prefix: str, schema: dict, desc_default: str = "") -> None:
        if not isinstance(schema, dict) or "properties" not in schema:
            add(path_prefix, "string", desc_default)
            return
        for prop_name, prop_schema in schema["properties"].items():
            col_name = f"{path_prefix}.{prop_name}"
            col_desc = prop_schema.get("description", "")
            col_type = prop_schema.get("type")
            if isinstance(col_type, list):
                col_type = delete_null_from_list(col_type)
            if col_type == "object":
                handle_object(col_name, prop_schema, col_desc)
            else:
                add(col_name, col_type or "string", col_desc, prop_schema.get("format"))

    for col, col_schema in properties.items():
        if col_schema.get("airbyte_type"):
            add(col, col_schema.get("airbyte_type"), col_schema.get("description", ""), col_schema.get("format"))
            continue

        if col_schema.get("anyOf"):
            object_branches = [
                d for d in col_schema.get("anyOf", []) if isinstance(d, dict) and "properties" in d
            ]
            if object_branches:
                for branch in object_branches:
                    handle_object(col, branch, col_schema.get("description", ""))
            else:
                add(col, "array", col_schema.get("description", ""))
            continue

        col_type = col_schema.get("type")
        if isinstance(col_type, list):
            col_type = delete_null_from_list(col_type)
        if col_type == "object":
            handle_object(col, col_schema, col_schema.get("description", ""))
        else:
            add(col, col_type, col_schema.get("description", ""), col_schema.get("format"))

    _dedupe_model_column_names(model_columns)

    pk = tb.get("config", {}).get("primaryKey") or []
    # Normalize PK names the same way model column ``name`` is snake_cased,
    # otherwise CamelCase Airbyte PKs never match and tests are skipped.
    constraints = [
        convert_value_to_system_standard(item)
        for sublist in pk
        for item in sublist
        if sublist != "null" and item and item != "null"
    ]
    for i in model_columns:
        if i["name"] in constraints:
            i["data_tests"] = ["not_null", "unique"]

    # Freshness warns only: Append + Deduped keeps old _airbyte_extracted_at on unchanged
    # rows, so static or empty tables would otherwise fail every run. Placed under
    # ``config:`` so both dbt-core and dbt Fusion (CI lint) accept it.
    source_yml_dict = {
        "name": prefix_with_tb_name,
        "identifier": prefix_with_tb_name,
        "description": "",
        "columns": source_columns,
        "config": {
            "freshness": {"warn_after": {"count": 24, "period": "hour"}},
            "loaded_at_field": "_airbyte_extracted_at",
        },
    }
    model_yml_dict = {"name": tb_name, "description": "", "columns": model_columns}
    return source_yml_dict, model_yml_dict


def group_by_namespace(data: dict) -> dict:
    grouped: dict[str, list] = defaultdict(list)
    for item in data.get("syncCatalog", {}).get("streams", []):
        namespace = item.get("stream", {}).get("namespace", "unknown")
        grouped[namespace].append(item)

    new_sync_catalog: dict[str, list] = {"syncCatalog": []}
    for namespace, streams in grouped.items():
        new_sync_catalog["syncCatalog"].append({"namespace": namespace, "streams": streams})
    return new_sync_catalog


def _normalize_connection_ids(raw: Any) -> list[str]:
    if raw is None or raw == "None" or raw == ["None"]:
        return []
    if isinstance(raw, str):
        return [raw] if raw and raw != "None" else []
    if isinstance(raw, list):
        return [c for c in raw if c and c != "None"]
    return []


async def generate_schemas_from_airbyte(
    project_dir: Path,
    *,
    workspace_id: str,
    connection_ids: list[str] | str | None,
    data_warehouse_platform: str = "bigquery",
) -> dict[str, Any]:
    """Generate staging models + ``models/source.yml`` from Airbyte syncCatalog.

    Always uses the v2 (normalized) mapping. Returns a summary dict.
    """
    ids = _normalize_connection_ids(connection_ids)
    if not ids or not workspace_id or workspace_id == "None":
        return {"generated": False, "reason": "no airbyte connections"}

    warehouse = (data_warehouse_platform or "bigquery").lower()
    project_dir = Path(project_dir)

    api_request_json = await airbyte_client.list_connections_config_api(workspace_id)
    destination_info = await airbyte_client.list_destinations_config_api(workspace_id)

    sources_by_name: dict[str, dict] = {}
    warnings: list[str] = []
    models_written = 0

    for connection_id in ids:
        for dest in destination_info.get("destinations", []):
            if dest.get("workspaceId") != workspace_id:
                continue
            destination_id = dest.get("destinationId")
            for conn in api_request_json.get("connections", []):
                if (
                    conn.get("destinationId") != destination_id
                    or conn.get("connectionId") != connection_id
                ):
                    continue

                if warehouse in ("bigquery", "", None):
                    database = dest.get("connectionConfiguration", {}).get("project_id")
                elif warehouse == "motherduck":
                    database = (
                        dest.get("connectionConfiguration", {}).get("destination_path") or ""
                    ).removeprefix("md:")
                else:
                    database = dest.get("connectionConfiguration", {}).get("database")

                grouped = group_by_namespace(conn)
                if warehouse == "motherduck" and conn.get("namespaceDefinition") == "custom_format":
                    warnings.append(
                        f"connection {connection_id}: destination-motherduck ignores the namespace "
                        f"'{conn.get('namespaceFormat')}' and writes to the destination schema; "
                        "use a table prefix per connection to keep sources apart"
                    )
                for s in grouped["syncCatalog"]:
                    sources: list[dict] = []
                    if warehouse == "motherduck":
                        # destination-motherduck writes every stream to its configured schema.
                        dataset = dest.get("connectionConfiguration", {}).get("schema") or "main"
                    elif s.get("namespace"):
                        dataset = (conn.get("namespaceFormat") or "").replace(
                            "${SOURCE_NAMESPACE}", s["namespace"]
                        )
                    elif "namespaceFormat" in conn:
                        dataset = conn["namespaceFormat"]
                    elif warehouse == "motherduck":
                        dataset = dest.get("connectionConfiguration", {}).get("schema")
                    else:
                        dataset = dest.get("connectionConfiguration", {}).get("dataset_id")

                    for k in s["streams"]:
                        prefix_with_name = (conn.get("prefix") or "") + k["stream"]["name"]
                        table_name = "stg_" + prefix_with_name
                        source_dict, model_dict = create_source_yml_dict(
                            k, table_name, prefix_with_name, warehouse
                        )
                        sources.append(source_dict)

                        col_list: list[tuple[str, str]] = []
                        excluded: list[str] = []
                        kept: list[dict] = []
                        for col in model_dict["columns"]:
                            col_name = col.pop("identifier", None)
                            if warehouse == "motherduck" and is_personal_data_column(col_name) and not col.get("data_tests"):
                                excluded.append(col["name"])
                                continue
                            kept.append(col)
                            col_list.append((col_name, col["name"]))
                        model_dict["columns"] = kept

                        model = {"version": 2, "models": [model_dict]}
                        staging_dir = project_dir / "models" / "staging" / str(dataset)
                        _write_yml(model, staging_dir, table_name)
                        _create_model(
                            project_dir,
                            warehouse,
                            str(dataset),
                            prefix_with_name,
                            table_name,
                            col_list,
                            excluded,
                        )
                        models_written += 1

                    entry = sources_by_name.setdefault(
                        str(dataset),
                        {"name": dataset, "database": database, "schema": dataset, "tables": []},
                    )
                    known = {t["name"] for t in entry["tables"]}
                    entry["tables"].extend(t for t in sources if t["name"] not in known)

    source_array = list(sources_by_name.values())
    for w in warnings:
        logger.warning(w)
    result = {"version": 2, "sources": source_array}
    _write_yml(result, project_dir / "models", "source")
    logger.info(
        "schema_from_airbyte wrote %s models under %s", models_written, project_dir
    )
    return {
        "generated": True,
        "models": models_written,
        "sources": len(source_array),
        "warnings": warnings,
    }

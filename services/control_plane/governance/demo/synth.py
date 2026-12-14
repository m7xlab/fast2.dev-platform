"""Synthesize a small demo dbt project (for tests + bundled demo sites).

``write_demo(root)`` writes a complete mini dbt project — ``dbt_project.yml``,
model SQL and a ``target/`` directory with realistic ``manifest.json`` +
``catalog.json`` — so :mod:`f2dc_site.builder` and :mod:`f2dq_site.builder` can
run without any warehouse connection. The fixture is deliberately shaped to
exercise every f2dc feature:

* sources + staging + dimensional models (node-level lineage),
* compiled SQL with CTEs, joins and ``SELECT *`` (column-level lineage — the
  catalog resolves the star),
* ``unique``/``not_null`` tests (primary-key flags) and ``relationships``
  tests (ERD edges),
* documented columns with warehouse types from the catalog.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PROJECT_NAME = "demo_sales"
PACKAGE_NAME = "demo_sales"

_SOURCE_COLS = {
    "customer_id": "STRING",
    "customer_name": "STRING",
    "customer_type": "STRING",
    "signup_date": "DATE",
}

_ORDERS_COLS = {
    "order_id": "INT64",
    "customer_id": "INT64",
    "ordered_at": "TIMESTAMP",
    "amount": "NUMERIC",
    "status": "STRING",
}


def _col(name: str, dtype: str, description: str) -> dict[str, Any]:
    return {"name": name, "description": description, "data_type": dtype, "meta": {}}


def _catalog_node(columns: dict[str, str]) -> dict[str, Any]:
    return {
        "columns": {
            name: {
                "name": name,
                "type": dtype,
                "index": i,
                "comment": None,
            }
            for i, (name, dtype) in enumerate(columns.items())
        },
        "metadata": {"type": "table", "schema": "analytics", "name": "x"},
        "stats": {},
    }


def _model(
    unique_id: str,
    name: str,
    *,
    description: str,
    raw: str,
    compiled: str,
    columns: list[dict[str, Any]],
    depends_on: list[str],
    materialized: str = "view",
) -> dict[str, Any]:
    return {
        "unique_id": unique_id,
        "name": name,
        "resource_type": "model",
        "package_name": PACKAGE_NAME,
        "fqn": [PACKAGE_NAME, name],
        "checksum": {"name": "sha256", "checksum": name},
        "original_file_path": f"models/{name}.sql",
        "path": f"{name}.sql",
        "language": "sql",
        "raw_code": raw,
        "compiled_code": compiled,
        "description": description,
        "columns": {c["name"]: c for c in columns},
        "config": {"materialized": materialized, "tags": []},
        "tags": ["demo"],
        "meta": {},
        "database": "demo_warehouse",
        "schema": "analytics",
        "alias": name,
        "relation_name": "`demo_warehouse.analytics." + name + "`",
        "depends_on": {"macros": [], "nodes": depends_on},
        "contract": {"enforced": False},
        "access": "protected",
        "group": None,
        "version": None,
        "latest_version": None,
    }


def _test(
    unique_id: str,
    name: str,
    *,
    attached_node: str,
    column_name: str,
    test_type: str,
    kwargs: dict[str, Any],
    refs: "list[str] | None" = None,
) -> dict[str, Any]:
    return {
        "unique_id": unique_id,
        "name": name,
        "resource_type": "test",
        "package_name": PACKAGE_NAME,
        "fqn": [PACKAGE_NAME, name],
        "checksum": {"name": "none", "checksum": ""},
        "alias": name,
        "path": f"{name}.sql",
        "original_file_path": f"tests/{name}.sql",
        "raw_code": "select 1",
        "compiled_code": "select 1",
        "description": "",
        "columns": {},
        "config": {"materialized": "test", "tags": []},
        "tags": [],
        "meta": {},
        "database": "demo_warehouse",
        "schema": "analytics_dbt_test__audit",
        "attached_node": attached_node,
        "column_name": column_name,
        "test_metadata": {"name": test_type, "kwargs": kwargs, "namespace": None},
        # Like dbt, a relationships test depends on the referenced node too.
        "depends_on": {"macros": [], "nodes": [*(refs or []), attached_node]},
    }


def _build_manifest() -> dict[str, Any]:
    stg_customers_id = f"model.{PACKAGE_NAME}.stg_customers"
    stg_orders_id = f"model.{PACKAGE_NAME}.stg_orders"
    dim_customers_id = f"model.{PACKAGE_NAME}.dim_customers"
    fct_orders_id = f"model.{PACKAGE_NAME}.fct_orders"
    src_customers_id = f"source.{PACKAGE_NAME}.raw.pos_customers"
    src_orders_id = f"source.{PACKAGE_NAME}.raw.pos_orders"

    nodes: dict[str, Any] = {}

    nodes[stg_customers_id] = _model(
        stg_customers_id,
        "stg_customers",
        description="Cleaned customer rows from the POS feed.",
        raw=(
            "select\n"
            "    customer_id,\n"
            "    customer_name,\n"
            "    customer_type,\n"
            "    signup_date\n"
            "from {{ source('raw', 'pos_customers') }}"
        ),
        compiled=(
            "select\n"
            "    customer_id,\n"
            "    customer_name,\n"
            "    customer_type,\n"
            "    signup_date\n"
            "from `demo_warehouse.raw.pos_customers`"
        ),
        columns=[
            _col("customer_id", "STRING", "POS customer identifier."),
            _col("customer_name", "STRING", "Display name."),
            _col("customer_type", "STRING", "Segment: retail / wholesale."),
            _col("signup_date", "DATE", "First-seen date."),
        ],
        depends_on=[src_customers_id],
    )

    nodes[stg_orders_id] = _model(
        stg_orders_id,
        "stg_orders",
        description="Cleaned order headers from the POS feed.",
        raw=(
            "select\n"
            "    order_id,\n"
            "    customer_id,\n"
            "    ordered_at,\n"
            "    amount,\n"
            "    status\n"
            "from {{ source('raw', 'pos_orders') }}"
        ),
        compiled=(
            "select\n"
            "    order_id,\n"
            "    customer_id,\n"
            "    ordered_at,\n"
            "    amount,\n"
            "    status\n"
            "from `demo_warehouse.raw.pos_orders`"
        ),
        columns=[
            _col("order_id", "INT64", "Order identifier."),
            _col("customer_id", "INT64", "Buying customer."),
            _col("ordered_at", "TIMESTAMP", "Placed-at timestamp."),
            _col("amount", "NUMERIC", "Order total."),
            _col("status", "STRING", "fulfilled / cancelled / pending."),
        ],
        depends_on=[src_orders_id],
    )

    nodes[dim_customers_id] = _model(
        dim_customers_id,
        "dim_customers",
        description="Customer dimension with lifetime order stats.",
        raw=(
            "with orders as (\n"
            "    select customer_id, min(ordered_at) as first_ordered_at,\n"
            "           count(*) as count_lifetime_orders\n"
            "    from {{ ref('stg_orders') }}\n"
            "    group by 1\n"
            ")\n"
            "select * from {{ ref('stg_customers') }}\n"
            "left join orders using (customer_id)"
        ),
        compiled=(
            "with orders as (\n"
            "    select customer_id, min(ordered_at) as first_ordered_at,\n"
            "           count(*) as count_lifetime_orders\n"
            "    from `demo_warehouse.analytics.stg_orders`\n"
            "    group by 1\n"
            ")\n"
            "select * from `demo_warehouse.analytics.stg_customers`\n"
            "left join orders using (customer_id)"
        ),
        columns=[
            _col("customer_id", "STRING", "Primary key."),
            _col("customer_name", "STRING", "Display name."),
            _col("customer_type", "STRING", "Segment."),
            _col("signup_date", "DATE", "First-seen date."),
            _col("first_ordered_at", "TIMESTAMP", "First order timestamp."),
            _col("count_lifetime_orders", "INT64", "Lifetime order count."),
        ],
        depends_on=[stg_customers_id, stg_orders_id],
        materialized="table",
    )

    nodes[fct_orders_id] = _model(
        fct_orders_id,
        "fct_orders",
        description="Order fact table enriched with customer attributes.",
        raw=(
            "select\n"
            "    o.order_id,\n"
            "    o.customer_id,\n"
            "    o.ordered_at,\n"
            "    o.amount,\n"
            "    o.status,\n"
            "    c.customer_type\n"
            "from {{ ref('stg_orders') }} o\n"
            "join {{ ref('dim_customers') }} c on o.customer_id = c.customer_id"
        ),
        compiled=(
            "select\n"
            "    o.order_id,\n"
            "    o.customer_id,\n"
            "    o.ordered_at,\n"
            "    o.amount,\n"
            "    o.status,\n"
            "    c.customer_type\n"
            "from `demo_warehouse.analytics.stg_orders` o\n"
            "join `demo_warehouse.analytics.dim_customers` c on o.customer_id = c.customer_id"
        ),
        columns=[
            _col("order_id", "INT64", "Primary key."),
            _col("customer_id", "INT64", "Buying customer."),
            _col("ordered_at", "TIMESTAMP", "Placed-at timestamp."),
            _col("amount", "NUMERIC", "Order total."),
            _col("status", "STRING", "Order status."),
            _col("customer_type", "STRING", "Customer segment."),
        ],
        depends_on=[stg_orders_id, dim_customers_id],
        materialized="table",
    )

    # Tests: PK flags + ERD relationships.
    nodes[f"test.{PACKAGE_NAME}.unique_dim_customers_customer_id"] = _test(
        f"test.{PACKAGE_NAME}.unique_dim_customers_customer_id",
        "unique_dim_customers_customer_id",
        attached_node=dim_customers_id,
        column_name="customer_id",
        test_type="unique",
        kwargs={"column_name": "customer_id", "model": "{{ ref('dim_customers') }}"},
    )
    nodes[f"test.{PACKAGE_NAME}.not_null_dim_customers_customer_id"] = _test(
        f"test.{PACKAGE_NAME}.not_null_dim_customers_customer_id",
        "not_null_dim_customers_customer_id",
        attached_node=dim_customers_id,
        column_name="customer_id",
        test_type="not_null",
        kwargs={"column_name": "customer_id", "model": "{{ ref('dim_customers') }}"},
    )
    nodes[f"test.{PACKAGE_NAME}.relationships_fct_orders_customer_id"] = _test(
        f"test.{PACKAGE_NAME}.relationships_fct_orders_customer_id",
        "relationships_fct_orders_customer_id",
        attached_node=fct_orders_id,
        column_name="customer_id",
        test_type="relationships",
        kwargs={
            "column_name": "customer_id",
            "to": "ref('dim_customers')",
            "field": "customer_id",
        },
        refs=[dim_customers_id],
    )
    nodes[f"test.{PACKAGE_NAME}.relationships_dim_customers_customer_id"] = _test(
        f"test.{PACKAGE_NAME}.relationships_dim_customers_customer_id",
        "relationships_dim_customers_customer_id",
        attached_node=dim_customers_id,
        column_name="customer_id",
        test_type="relationships",
        kwargs={
            "column_name": "customer_id",
            "to": "ref('stg_customers')",
            "field": "customer_id",
        },
        refs=[stg_customers_id],
    )

    sources = {
        src_customers_id: {
            "unique_id": src_customers_id,
            "name": "pos_customers",
            "source_name": "raw",
            "fqn": [PACKAGE_NAME, "raw", "pos_customers"],
            "path": "models/sources.yml",
            "original_file_path": "models/sources.yml",
            "source_description": "",
            "resource_type": "source",
            "package_name": PACKAGE_NAME,
            "description": "Raw POS customer feed.",
            "database": "demo_warehouse",
            "schema": "raw",
            "relation_name": "`demo_warehouse.raw.pos_customers`",
            "columns": {
                k: _col(k, v, "Raw feed column.") for k, v in _SOURCE_COLS.items()
            },
            "tags": ["raw"],
            "meta": {},
            "loader": "fivetran",
            "identifier": "pos_customers",
        },
        src_orders_id: {
            "unique_id": src_orders_id,
            "name": "pos_orders",
            "source_name": "raw",
            "fqn": [PACKAGE_NAME, "raw", "pos_orders"],
            "path": "models/sources.yml",
            "original_file_path": "models/sources.yml",
            "source_description": "",
            "resource_type": "source",
            "package_name": PACKAGE_NAME,
            "description": "Raw POS order feed.",
            "database": "demo_warehouse",
            "schema": "raw",
            "relation_name": "`demo_warehouse.raw.pos_orders`",
            "columns": {
                k: _col(k, v, "Raw feed column.") for k, v in _ORDERS_COLS.items()
            },
            "tags": ["raw"],
            "meta": {},
            "loader": "fivetran",
            "identifier": "pos_orders",
        },
    }

    parent_map = {
        src_customers_id: [],
        src_orders_id: [],
        stg_customers_id: [src_customers_id],
        stg_orders_id: [src_orders_id],
        dim_customers_id: [stg_customers_id, stg_orders_id],
        fct_orders_id: [stg_orders_id, dim_customers_id],
    }
    for uid in nodes:
        parent_map.setdefault(uid, nodes[uid].get("depends_on", {}).get("nodes", []))

    return {
        "metadata": {
            "project_name": PROJECT_NAME,
            "adapter_type": "bigquery",
            "dbt_schema_version": "https://schemas.getdbt.com/dbt/manifest/v12.json",
        },
        "nodes": nodes,
        "sources": sources,
        "parent_map": parent_map,
        "child_map": {},
        "metrics": {},
        "exposures": {},
        "semantic_models": {},
        "saved_queries": {},
        "unit_tests": {},
        "macros": {},
    }


def _build_catalog() -> dict[str, Any]:
    nodes = {
        f"model.{PACKAGE_NAME}.stg_customers": _catalog_node(_SOURCE_COLS),
        f"model.{PACKAGE_NAME}.stg_orders": _catalog_node(_ORDERS_COLS),
        f"model.{PACKAGE_NAME}.dim_customers": _catalog_node(
            {
                **_SOURCE_COLS,
                "first_ordered_at": "TIMESTAMP",
                "count_lifetime_orders": "INT64",
            }
        ),
        f"model.{PACKAGE_NAME}.fct_orders": _catalog_node(
            {
                **_ORDERS_COLS,
                "customer_type": "STRING",
            }
        ),
    }
    sources = {
        f"source.{PACKAGE_NAME}.raw.pos_customers": _catalog_node(_SOURCE_COLS),
        f"source.{PACKAGE_NAME}.raw.pos_orders": _catalog_node(_ORDERS_COLS),
    }
    return {
        "metadata": {
            "project_name": PROJECT_NAME,
            "adapter_type": "bigquery",
            "dbt_schema_version": "https://schemas.getdbt.com/dbt/catalog/v1.json",
        },
        "nodes": nodes,
        "sources": sources,
        "errors": None,
    }


def write_demo(root: "str | Path") -> "tuple[Path, dict[str, Any]]":
    """Write the demo project under *root* and return ``(project_dir, meta)``.

    The project lives at ``<root>/demo_sales`` with a ready-made ``target/``
    (manifest + catalog) — no warehouse, no dbt invocation required.
    """
    project = Path(root) / PROJECT_NAME
    (project / "models").mkdir(parents=True, exist_ok=True)
    (project / "target").mkdir(parents=True, exist_ok=True)

    (project / "dbt_project.yml").write_text(
        "name: demo_sales\nversion: '1.0.0'\nconfig-version: 2\nprofile: demo_sales\n"
        "model-paths: ['models']\n",
        encoding="utf-8",
    )
    manifest = _build_manifest()
    catalog = _build_catalog()
    (project / "target" / "manifest.json").write_text(
        json.dumps(manifest, indent=1, sort_keys=True), encoding="utf-8"
    )
    (project / "target" / "catalog.json").write_text(
        json.dumps(catalog, indent=1, sort_keys=True), encoding="utf-8"
    )

    meta = {
        "name": PROJECT_NAME,
        "project_dir": str(project),
        "models": sum(1 for uid in manifest["nodes"] if uid.startswith("model.")),
        "tests": sum(1 for uid in manifest["nodes"] if uid.startswith("test.")),
        "sources": len(manifest["sources"]),
    }
    return project, meta

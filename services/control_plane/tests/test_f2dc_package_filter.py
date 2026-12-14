"""Package-content exclusion — installed dbt packages never reach the catalog.

A dbt package is an extension for manipulations, not part of the project's
catalog. The engine scopes the loaded artifacts to the root project's own
content (``f2dc_engine.artifacts.scope_to_project``) so EVERY downstream
section — nodes/tree, counts, lineage graph, column lineage, ERD, health, the
data.gz payload and the api tree — is consistently package-free.

The fixtures here mix project nodes and package nodes (``package_name``
differs) across every resource kind and assert:

* package models/seeds/snapshots/tests/operations/sources/collections are
  absent from every output section,
* a project model referencing a package model (``ref('pkg_utils', ...)``)
  yields NO dangling edge and no crash (edges dropped silently),
* project nodes are fully unaffected (columns, test badges, lineage).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

PROJECT = "my_proj"
PACKAGE = "pkg_utils"


# ---------------------------------------------------------------------------
# Fixture — synthetic manifest + catalog with project AND package content
# ---------------------------------------------------------------------------


def _entity(
    unique_id: str,
    name: str,
    *,
    package: str = PROJECT,
    database: str = "my_db",
    schema: str = "my_schema",
    columns: dict | None = None,
    compiled: str = "",
    raw: str = "",
    depends_on: list | None = None,
    materialized: str = "view",
    extra: dict | None = None,
) -> dict:
    return {
        "unique_id": unique_id,
        "name": name,
        "package_name": package,
        "original_file_path": (
            f"models/{name}.sql" if package == PROJECT else f"dbt_packages/{package}/models/{name}.sql"
        ),
        "database": database,
        "schema": schema,
        "alias": name,
        "columns": columns or {},
        "raw_code": raw or compiled,
        "compiled_code": compiled,
        "depends_on": {"macros": [], "nodes": depends_on or []},
        "config": {"materialized": materialized},
        "description": "",
        "tags": [],
        "meta": {},
        **(extra or {}),
    }


def _test_node(
    unique_id: str,
    name: str,
    *,
    attached: str | None,
    column: str | None,
    test_type: str | None,
    namespace: str | None = None,
    package: str = PROJECT,
    kwargs: dict | None = None,
) -> dict:
    metadata = (
        {"name": test_type, "namespace": namespace, "kwargs": kwargs or {}}
        if test_type
        else None
    )
    return {
        "unique_id": unique_id,
        "name": name,
        "package_name": package,
        "original_file_path": f"tests/{name}.sql",
        "attached_node": attached,
        "column_name": column,
        "test_metadata": metadata,
        "description": "",
        "columns": {},
        "depends_on": {"macros": [], "nodes": [attached] if attached else []},
    }


def _build_manifest() -> dict:
    nodes = {
        # --- project content (all must survive) -------------------------
        "model.my_proj.stg_sales": _entity(
            "model.my_proj.stg_sales",
            "stg_sales",
            compiled="select id, amount from \"my_db\".\"raw_schema\".\"raw_sales\"",
            columns={
                "id": {"name": "id", "description": "pk"},
                "amount": {"name": "amount", "description": ""},
            },
            depends_on=["source.my_proj.raw_sales"],
        ),
        "model.my_proj.fct_sales": _entity(
            "model.my_proj.fct_sales",
            "fct_sales",
            compiled=(
                "select s.id as id, s.amount as amount, p.helper as helper "
                "from \"my_db\".\"my_schema\".\"stg_sales\" s "
                "join \"my_db\".\"pkg_schema\".\"pkg_helper\" p on s.id = p.id"
            ),
            columns={
                "id": {"name": "id", "description": "pk"},
                "amount": {"name": "amount", "description": ""},
                "helper": {"name": "helper", "description": "from the package"},
            },
            # the ref('pkg_utils', ...) parent must dangle away silently
            depends_on=["model.my_proj.stg_sales", "model.pkg_utils.pkg_helper"],
        ),
        "seed.my_proj.codes": _entity(
            "seed.my_proj.codes",
            "codes",
            compiled="select * from \"my_db\".\"my_schema\".\"codes\"",
            columns={"code": {"name": "code", "description": ""}},
            materialized="seed",
        ),
        "snapshot.my_proj.snap_sales": _entity(
            "snapshot.my_proj.snap_sales",
            "snap_sales",
            compiled="select * from \"my_db\".\"my_schema\".\"stg_sales\"",
            columns={"id": {"name": "id", "description": ""}},
            materialized="snapshot",
        ),
        "operation.my_proj.my_op": _entity(
            "operation.my_proj.my_op", "my_op", compiled="select 1"
        ),
        # project core tests (namespace None) — stay
        "test.my_proj.unique_stg_sales_id": _test_node(
            "test.my_proj.unique_stg_sales_id",
            "unique_stg_sales_id",
            attached="model.my_proj.stg_sales",
            column="id",
            test_type="unique",
        ),
        "test.my_proj.not_null_stg_sales_id": _test_node(
            "test.my_proj.not_null_stg_sales_id",
            "not_null_stg_sales_id",
            attached="model.my_proj.stg_sales",
            column="id",
            test_type="not_null",
        ),
        # project-authored relationships test — kept, but its ERD edge points
        # at a package model and must dangle away silently
        "test.my_proj.relationships_fct_to_pkg": _test_node(
            "test.my_proj.relationships_fct_to_pkg",
            "relationships_fct_to_pkg",
            attached="model.my_proj.fct_sales",
            column="id",
            test_type="relationships",
            kwargs={"to": "ref('pkg_utils', 'pkg_helper')", "field": "id"},
        ),
        # project-to-project relationships test — the ERD edge must survive
        "test.my_proj.relationships_fct_to_stg": _test_node(
            "test.my_proj.relationships_fct_to_stg",
            "relationships_fct_to_stg",
            attached="model.my_proj.fct_sales",
            column="id",
            test_type="relationships",
            kwargs={"to": "ref('stg_sales')", "field": "id"},
        ),
        # package-authored generic test APPLIED on a project model — excluded
        "test.my_proj.expression_is_true_pkg_test": _test_node(
            "test.my_proj.expression_is_true_pkg_test",
            "expression_is_true_pkg_test",
            attached="model.my_proj.stg_sales",
            column="id",
            test_type="expression_is_true",
            namespace="dbt_utils",
        ),
        # --- package content (all must vanish) --------------------------
        "model.pkg_utils.pkg_helper": _entity(
            "model.pkg_utils.pkg_helper",
            "pkg_helper",
            package=PACKAGE,
            schema="pkg_schema",
            compiled="select id, helper from \"my_db\".\"pkg_schema\".\"pkg_raw\"",
            columns={
                "id": {"name": "id", "description": ""},
                "helper": {"name": "helper", "description": ""},
            },
            depends_on=["source.pkg_utils.pkg_raw"],
        ),
        "seed.pkg_utils.pkg_seed": _entity(
            "seed.pkg_utils.pkg_seed",
            "pkg_seed",
            package=PACKAGE,
            schema="pkg_schema",
            compiled="select 1",
            columns={},
            materialized="seed",
        ),
        "snapshot.pkg_utils.pkg_snap": _entity(
            "snapshot.pkg_utils.pkg_snap",
            "pkg_snap",
            package=PACKAGE,
            schema="pkg_schema",
            compiled="select 1",
            columns={},
            materialized="snapshot",
        ),
        "operation.pkg_utils.pkg_op": _entity(
            "operation.pkg_utils.pkg_op", "pkg_op", package=PACKAGE, compiled="select 1"
        ),
        "test.pkg_utils.not_null_pkg_helper_id": _test_node(
            "test.pkg_utils.not_null_pkg_helper_id",
            "not_null_pkg_helper_id",
            attached="model.pkg_utils.pkg_helper",
            column="id",
            test_type="not_null",
            package=PACKAGE,
        ),
    }
    sources = {
        "source.my_proj.raw_sales": _entity(
            "source.my_proj.raw_sales",
            "raw_sales",
            database="my_db",
            schema="raw_schema",
            columns={"id": {"name": "id", "description": ""}, "amount": {"name": "amount", "description": ""}},
        ),
        "source.pkg_utils.pkg_raw": _entity(
            "source.pkg_utils.pkg_raw",
            "pkg_raw",
            package=PACKAGE,
            database="my_db",
            schema="pkg_schema",
            columns={},
        ),
    }
    metrics = {
        "metric.my_proj.revenue": _entity("metric.my_proj.revenue", "revenue"),
        "metric.pkg_utils.pkg_metric": _entity(
            "metric.pkg_utils.pkg_metric", "pkg_metric", package=PACKAGE
        ),
    }
    exposures = {
        "exposure.my_proj.dash": _entity("exposure.my_proj.dash", "dash"),
        "exposure.pkg_utils.pkg_dash": _entity(
            "exposure.pkg_utils.pkg_dash", "pkg_dash", package=PACKAGE
        ),
    }

    all_ids = {**nodes, **sources, **metrics, **exposures}
    parent_map = {
        uid: list(e.get("depends_on", {}).get("nodes") or []) for uid, e in all_ids.items()
    }
    child_map: dict = {}
    for uid, parents in parent_map.items():
        for parent in parents:
            child_map.setdefault(parent, []).append(uid)

    return {
        "metadata": {
            "project_name": PROJECT,
            "adapter_type": "postgres",
        },
        "nodes": nodes,
        "sources": sources,
        "metrics": metrics,
        "exposures": exposures,
        "semantic_models": {},
        "saved_queries": {},
        "unit_tests": {},
        "parent_map": parent_map,
        "child_map": child_map,
    }


def _build_catalog() -> dict:
    def node(columns: dict[str, str]) -> dict:
        return {
            "columns": {
                name: {"name": name, "type": dtype, "index": i, "comment": None}
                for i, (name, dtype) in enumerate(columns.items())
            },
            "metadata": {},
            "stats": {},
        }

    return {
        "nodes": {
            "model.my_proj.stg_sales": node({"id": "INT64", "amount": "NUMERIC"}),
            "model.my_proj.fct_sales": node({"id": "INT64", "amount": "NUMERIC", "helper": "STRING"}),
            "model.pkg_utils.pkg_helper": node({"id": "INT64", "helper": "STRING"}),
        },
        "sources": {
            "source.my_proj.raw_sales": node({"id": "INT64", "amount": "NUMERIC"}),
        },
    }


def _write_project(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    target = proj / "target"
    target.mkdir(parents=True)
    (target / "manifest.json").write_text(json.dumps(_build_manifest()), encoding="utf-8")
    (target / "catalog.json").write_text(json.dumps(_build_catalog()), encoding="utf-8")
    (target / "run_results.json").write_text(
        json.dumps(
            {
                "results": [
                    {"unique_id": "test.my_proj.unique_stg_sales_id", "status": "pass", "failures": 0},
                    # package-content tests — must NOT surface in health
                    {"unique_id": "test.my_proj.expression_is_true_pkg_test", "status": "fail", "failures": 3},
                    {"unique_id": "test.pkg_utils.not_null_pkg_helper_id", "status": "pass", "failures": 0},
                ]
            }
        ),
        encoding="utf-8",
    )
    return proj


#: Every unique_id the scoped catalog must contain (and nothing else).
PROJECT_IDS = {
    "model.my_proj.stg_sales",
    "model.my_proj.fct_sales",
    "seed.my_proj.codes",
    "snapshot.my_proj.snap_sales",
    "operation.my_proj.my_op",
    "test.my_proj.unique_stg_sales_id",
    "test.my_proj.not_null_stg_sales_id",
    "test.my_proj.relationships_fct_to_pkg",
    "test.my_proj.relationships_fct_to_stg",
    "source.my_proj.raw_sales",
    "metric.my_proj.revenue",
    "exposure.my_proj.dash",
}

PACKAGE_IDS = {
    "model.pkg_utils.pkg_helper",
    "seed.pkg_utils.pkg_seed",
    "snapshot.pkg_utils.pkg_snap",
    "operation.pkg_utils.pkg_op",
    "test.pkg_utils.not_null_pkg_helper_id",
    "test.my_proj.expression_is_true_pkg_test",  # dbt_utils-authored test
    "source.pkg_utils.pkg_raw",
    "metric.pkg_utils.pkg_metric",
    "exposure.pkg_utils.pkg_dash",
}


def _fake_dbterd(_artifacts_dir, algo: str) -> dict:
    """What dbterd reports for this manifest's two relationships tests.

    The synthetic manifest is not a full dbt artifact, so dbterd itself is
    stubbed; the package filter on the ERD edges is what is under test.
    """
    if algo != "test_relationship":
        return {"nodes": [], "edges": []}
    return {
        "nodes": [],
        "edges": [
            {"from_id": "model.my_proj.fct_sales", "to_id": "model.pkg_utils.pkg_helper",
             "from_columns": ["id"], "to_columns": ["id"]},
            {"from_id": "model.my_proj.fct_sales", "to_id": "model.my_proj.stg_sales",
             "from_columns": ["id"], "to_columns": ["id"]},
        ],
    }


@pytest.fixture(scope="module")
def data(tmp_path_factory) -> dict:
    from app.f2dc_engine import erd
    from app.f2dc_engine.generate import build_data

    proj = _write_project(tmp_path_factory.mktemp("f2dc_pkg_filter"))
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(erd, "_run_dbterd", _fake_dbterd)
        return build_data(proj, project_name="proj-dir-name")


# ---------------------------------------------------------------------------
# is_project_node / scope_to_project unit semantics
# ---------------------------------------------------------------------------


def test_is_project_node_package_name_tag() -> None:
    from app.f2dc_engine.artifacts import is_project_node

    assert is_project_node({"package_name": PROJECT}, PROJECT)
    assert not is_project_node({"package_name": PACKAGE}, PROJECT)
    assert not is_project_node({}, PROJECT)


def test_is_project_node_package_authored_tests_excluded() -> None:
    from app.f2dc_engine.artifacts import is_project_node

    # core dbt test (no namespace) and project-defined generic tests stay
    assert is_project_node({"package_name": PROJECT, "test_metadata": {"name": "unique"}}, PROJECT)
    assert is_project_node(
        {"package_name": PROJECT, "test_metadata": {"namespace": PROJECT}}, PROJECT
    )
    # generic tests authored by an installed package are package content,
    # even though the test node carries the project's package_name
    assert not is_project_node(
        {"package_name": PROJECT, "test_metadata": {"namespace": "dbt_utils"}}, PROJECT
    )


def test_scope_fails_open_without_project_name() -> None:
    from app.f2dc_engine.artifacts import scope_to_project

    manifest = {"metadata": {}, "nodes": {"model.x.y": {"package_name": "x"}}}
    scoped, _ = scope_to_project(manifest, {})
    assert scoped is manifest  # untouched


# ---------------------------------------------------------------------------
# Every output section is package-free
# ---------------------------------------------------------------------------


def test_nodes_contain_project_only(data) -> None:
    assert set(data["nodes"]) == PROJECT_IDS - {
        "test.my_proj.unique_stg_sales_id",
        "test.my_proj.not_null_stg_sales_id",
        "test.my_proj.relationships_fct_to_pkg",
        "test.my_proj.relationships_fct_to_stg",
    }  # tests get no node record (as before); everything else is exact
    assert not (set(data["nodes"]) & PACKAGE_IDS)


def test_tree_is_package_free(data) -> None:
    tree_ids = {
        uid
        for schemas in data["tree"]["byDatabase"].values()
        for ids in schemas.values()
        for uid in ids
    }
    assert "model.my_proj.stg_sales" in tree_ids
    assert "model.my_proj.fct_sales" in tree_ids
    assert not (tree_ids & PACKAGE_IDS)


def test_counts_are_project_only(data) -> None:
    counts = data["metadata"]["counts"]
    assert counts == {
        "model": 2,
        "seed": 1,
        "snapshot": 1,
        "test": 4,
        "operation": 1,
        "source": 1,
        "metric": 1,
        "exposure": 1,
    }


def test_graph_has_no_dangling_edges(data) -> None:
    edges = {(e["source"], e["target"]) for e in data["lineage"]["edges"]}
    assert ("source.my_proj.raw_sales", "model.my_proj.stg_sales") in edges
    assert ("model.my_proj.stg_sales", "model.my_proj.fct_sales") in edges
    for source, target in edges:
        assert source in PROJECT_IDS and target in PROJECT_IDS
    # the ref('pkg_utils', 'pkg_helper') parent is dropped silently
    assert data["lineage"]["parents"]["model.my_proj.fct_sales"] == [
        "model.my_proj.stg_sales"
    ]


def test_column_lineage_drops_package_leaves_only(data) -> None:
    column_lineage = data["columnLineage"]
    assert not any(key.split(".")[1] == PACKAGE for key in column_lineage)
    # project-internal lineage is intact…
    assert {"node": "model.my_proj.stg_sales", "column": "amount"} in column_lineage[
        "model.my_proj.fct_sales.amount"
    ]
    assert {"node": "source.my_proj.raw_sales", "column": "id"} in column_lineage[
        "model.my_proj.stg_sales.id"
    ]
    # …while the fully package-derived column dangles away with no entry
    assert "model.my_proj.fct_sales.helper" not in column_lineage
    # honest skip accounting: both project models were analyzed
    assert data["columnLineageMeta"]["skipped"] == 0


def test_erd_is_package_free_with_no_dangling_edges(data) -> None:
    erd = data["erd"]
    node_ids = {n["id"] for n in erd["nodes"]}
    assert {"model.my_proj.stg_sales", "model.my_proj.fct_sales"} <= node_ids
    assert not (node_ids & PACKAGE_IDS)
    pairs = {(e["from_id"], e["to_id"]) for e in erd["edges"]}
    assert pairs == {("model.my_proj.fct_sales", "model.my_proj.stg_sales")}
    for from_id, to_id in pairs:
        assert from_id in node_ids and to_id in node_ids


def test_health_excludes_package_tests_and_findings(data) -> None:
    health = data["health"]
    rules = {
        f["rule"]
        for findings in health["testResults"]["categories"].values()
        for f in findings
    }
    assert rules == {"unique_stg_sales_id"}
    assert health["testResults"]["summary"]["total"] == 1
    flat = json.dumps(health)
    assert "pkg_utils" not in flat
    assert "expression_is_true_pkg_test" not in flat


# ---------------------------------------------------------------------------
# Regression — project nodes are unaffected
# ---------------------------------------------------------------------------


def test_project_nodes_unaffected(data) -> None:
    node = data["nodes"]["model.my_proj.stg_sales"]
    assert {c["name"] for c in node["columns"]} == {"id", "amount"}
    id_tests = next(c for c in node["columns"] if c["name"] == "id")["tests"]
    # project-authored test badges stay, package-authored ones don't
    assert id_tests == ["not_null", "unique"]
    assert node["compiled_code"].startswith("select id, amount")
    assert node["package"] == PROJECT


def test_registry_counters_are_project_only(tmp_path) -> None:
    """``model_count``/``column_count`` in the DB rows never count packages."""
    from app.services.catalog.registry import _count_columns, _count_models

    manifest = _build_manifest()
    assert _count_models(manifest) == 2
    assert _count_columns(manifest) == 2 + 3  # stg_sales + fct_sales columns
    # no project name -> fail open, exactly like the engine filter
    assert _count_models({"nodes": manifest["nodes"]}) == 3


def test_generate_summary_reports_project_only_counts(tmp_path) -> None:
    from app.f2dc_engine.generate import generate

    proj = _write_project(tmp_path)
    result = generate(proj, out_dir=tmp_path / "out", project_name="proj")
    assert result.ok, result.error
    assert result.summary["models"] == 2
    assert result.summary["nodes"] == 8  # 6 physical + 2 collection envelopes
    assert result.summary["lineage_edges"] == 2

    payload = json.loads((tmp_path / "out" / "f2dc-data.json").read_text(encoding="utf-8"))
    api_index = json.loads(
        (tmp_path / "out" / "api" / "v1" / "index.json").read_text(encoding="utf-8")
    )
    for doc_ids in (
        set(payload["nodes"]),
        {stub["id"] for stub in api_index["nodes"]},
    ):
        assert not (doc_ids & PACKAGE_IDS)

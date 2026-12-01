"""f2dc engine contract tests — the data-dict + REST-API shape is pinned here.

Mirrors the discipline of the ``test_f2dq_json_contract.py`` suite: the engine
is exercised end-to-end on a synthesized demo project and the emitted artefacts
(``f2dc-data.json(.gz)`` + the static ``api/v1/`` tree) are asserted so future
refactors can't quietly change the contract the f2dc router / React SPA rely on.

"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def demo_payload(tmp_path_factory) -> tuple[Path, Path, dict]:
    """Generate the f2dc payload once for the synthesized demo project."""
    from app.f2dc_engine.generate import generate
    from demo.synth import write_demo

    root = tmp_path_factory.mktemp("f2dc_demo")
    proj, meta = write_demo(root)
    out = root / "f2dc"
    result = generate(proj, out_dir=out, project_name=meta["name"])
    assert result.ok, result.error
    return proj, out, result.summary


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Generation summary
# ---------------------------------------------------------------------------


def test_summary_reports_expected_counts(demo_payload) -> None:
    _, _, summary = demo_payload
    assert summary["models"] == 4
    assert summary["nodes"] == 6
    assert summary["lineage_edges"] == 6
    assert summary["column_lineage_edges"] > 0
    assert summary["erd_edges"] == 2
    assert summary["erd_algo"] == "test_relationship"
    assert summary["column_lineage_skipped"] == 0
    assert summary["column_lineage_uncompiled"] == 0
    assert summary["column_lineage_unparsed"] == 0
    assert summary["column_lineage_no_columns"] == 0


# ---------------------------------------------------------------------------
# Artefact contract (external payload + REST tree)
# ---------------------------------------------------------------------------


def test_payload_file_contract(demo_payload) -> None:
    _, out, _ = demo_payload
    plain = out / "f2dc-data.json"
    gz = out / "f2dc-data.json.gz"
    assert plain.is_file() and gz.is_file()
    # The gzip payload is byte-equivalent to the plain JSON (deterministic).
    assert gzip.decompress(gz.read_bytes()) == plain.read_bytes()


def test_rest_tree_contract(demo_payload) -> None:
    _, out, summary = demo_payload
    api = out / "api" / "v1"
    for rel in (
        "index.json",
        "lineage.json",
        "health.json",
        "column-lineage.json",
    ):
        assert (api / rel).is_file(), f"missing api/v1/{rel}"
    for rel in (
        "schema/index.schema.json",
        "schema/node.schema.json",
        "schema/lineage.schema.json",
        "schema/health.schema.json",
        "schema/column-lineage.schema.json",
    ):
        assert (api / rel).is_file(), f"missing api/v1/{rel}"
    node_docs = sorted((api / "nodes").glob("*.json"))
    assert len(node_docs) == summary["nodes"]


def test_data_dict_shape(demo_payload) -> None:
    _, out, _ = demo_payload
    data = _read_json(out / "f2dc-data.json")
    for key in (
        "metadata",
        "nodes",
        "lineage",
        "columnLineage",
        "columnLineageMeta",
        "erd",
        "tree",
        "readme",
        "health",
    ):
        assert key in data, f"f2dc-data.json missing {key}"

    meta = data["metadata"]
    assert meta["project_name"]
    assert meta["generated_at"]
    assert "counts" in meta
    assert "erd_algo" in meta

    lineage = data["lineage"]
    for key in ("edges", "parents", "children"):
        assert key in lineage

    assert set(data["columnLineageMeta"]) == {
        "skipped",
        "uncompiled",
        "unparsed",
        "no_columns",
    }

    assert {"nodes", "edges"} <= set(data["erd"])
    assert {"byDatabase"} <= set(data["tree"])


def test_api_index_stubs_and_node_docs_are_self_contained(demo_payload) -> None:
    _, out, _ = demo_payload
    api = out / "api" / "v1"
    index = _read_json(api / "index.json")
    assert {"metadata", "counts", "nodes"} <= set(index)
    assert all(stub["node_url"] == f"nodes/{stub['id']}.json" for stub in index["nodes"])

    doc = _read_json(api / "nodes" / "model.demo_sales.dim_customers.json")
    for key in (
        "id",
        "name",
        "columns",
        "compiled_code",
        "depends_on",
        "referenced_by",
        "columnLineage",
        "column_referenced_by",
    ):
        assert key in doc, f"node doc missing {key}"
    assert "model.demo_sales.stg_customers" in doc["depends_on"]


def test_api_column_lineage_doc(demo_payload) -> None:
    _, out, _ = demo_payload
    col = _read_json(out / "api" / "v1" / "column-lineage.json")
    assert set(col) >= {"skipped", "edges", "children"}
    assert isinstance(col["edges"], dict)


# ---------------------------------------------------------------------------
# Extraction semantics
# ---------------------------------------------------------------------------


def test_column_lineage_resolves_select_star_from_catalog(demo_payload) -> None:
    """``select *`` columns resolve through catalog.json (the whole point)."""
    _, out, _ = demo_payload
    edges = _read_json(out / "f2dc-data.json")["columnLineage"]

    star_col = edges["model.demo_sales.dim_customers.first_ordered_at"]
    assert {"node": "model.demo_sales.stg_orders", "column": "ordered_at"} in star_col

    name_col = edges["model.demo_sales.fct_orders.customer_type"]
    assert {"node": "model.demo_sales.dim_customers", "column": "customer_type"} in name_col


def test_column_lineage_inverted_impact_map(demo_payload) -> None:
    _, out, _ = demo_payload
    children = _read_json(out / "api" / "v1" / "column-lineage.json")["children"]
    upstream_key = "model.demo_sales.stg_orders.order_id"
    downstream = {f"{c['node']}.{c['column']}" for c in children[upstream_key]}
    assert "model.demo_sales.fct_orders.order_id" in downstream


def test_erd_relationship_tests_and_pk_flags(demo_payload) -> None:
    _, out, _ = demo_payload
    erd = _read_json(out / "f2dc-data.json")["erd"]
    pairs = {(e["from_id"], e["to_id"]) for e in erd["edges"]}
    assert (
        "model.demo_sales.fct_orders",
        "model.demo_sales.dim_customers",
    ) in pairs
    assert (
        "model.demo_sales.dim_customers",
        "model.demo_sales.stg_customers",
    ) in pairs

    dim = next(n for n in erd["nodes"] if n["id"] == "model.demo_sales.dim_customers")
    flags = {
        c["name"]: (c["is_primary_key"], c["is_foreign_key"]) for c in dim["columns"]
    }
    assert flags["customer_id"][0] is True  # unique + not_null -> PK
    fct = next(n for n in erd["nodes"] if n["id"] == "model.demo_sales.fct_orders")
    fk = {c["name"]: c["is_foreign_key"] for c in fct["columns"]}
    assert fk["customer_id"] is True


def test_node_record_carries_sql_columns_and_tests(demo_payload) -> None:
    _, out, _ = demo_payload
    nodes = _read_json(out / "f2dc-data.json")["nodes"]
    node = nodes["model.demo_sales.dim_customers"]
    assert "select" in node["compiled_code"].lower()
    col_names = {c["name"] for c in node["columns"]}
    assert "count_lifetime_orders" in col_names
    tests = [t for c in node["columns"] for t in (c.get("tests") or [])]
    assert any("unique" in str(t) for t in tests)


# ---------------------------------------------------------------------------
# dbt 1.12 field-name fallback chain
# ---------------------------------------------------------------------------


def test_legacy_raw_sql_compiled_sql_fallback(tmp_path) -> None:
    """Pre-1.12 manifests (``raw_sql``/``compiled_sql``) still yield SQL."""
    from app.f2dc_engine.generate import build_data

    proj = tmp_path / "legacy_proj"
    (proj / "target").mkdir(parents=True)
    manifest = {
        "metadata": {"adapter_type": "postgres"},
        "nodes": {
            "model.legacy.thing": {
                "unique_id": "model.legacy.thing",
                "name": "thing",
                "package_name": "legacy",
                "database": "db",
                "schema": "public",
                "columns": {"id": {"name": "id", "description": "pk"}},
                "raw_sql": "select id from raw_things",
                "compiled_sql": "select id from raw_things",
                "depends_on": {"nodes": []},
                "config": {"materialized": "table"},
            }
        },
        "sources": {},
    }
    (proj / "target" / "manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    data = build_data(proj, project_name="legacy")
    node = data["nodes"]["model.legacy.thing"]
    assert "select id from raw_things" in node["raw_code"]
    assert "select id from raw_things" in node["compiled_code"]
    # Upstream contract: a column whose leaves don't map to a dbt node
    # (raw_things is not in the manifest) gets NO entry — and it is NOT
    # counted as skipped (the model itself was processed fine).
    assert "model.legacy.thing.id" not in data["columnLineage"]
    assert data["columnLineageMeta"]["skipped"] == 0


def test_missing_catalog_degrades_gracefully(tmp_path) -> None:
    """A project with no catalog.json still generates; no exception escapes."""
    from app.f2dc_engine.generate import generate
    from demo.synth import write_demo

    root = tmp_path / "nocat"
    proj, _ = write_demo(root)
    (proj / "target" / "catalog.json").unlink()
    out = tmp_path / "nocat_payload"
    result = generate(proj, out_dir=out, project_name="nocat")
    assert result.ok
    assert (out / "f2dc-data.json").is_file()
    assert (out / "api" / "v1" / "column-lineage.json").is_file()
    assert result.summary["nodes"] == 6


# ---------------------------------------------------------------------------
# Skip-accounting regression (f2dc completeness bug)
# ---------------------------------------------------------------------------


def test_uncompiled_models_are_counted_not_silently_dropped(tmp_path) -> None:
    """A model with empty ``compiled_code`` must be COUNTED, not silently dropped.

    Regression: column-lineage extraction used to ``continue`` on empty
    compiled SQL without bumping ``skipped``, so the run reported
    ``column_lineage_skipped: 0`` while 26/35 models were omitted. Whenever any
    model is omitted from column-lineage extraction, the reported skip count
    must be non-zero and name the cause.
    """
    from app.f2dc_engine.generate import generate

    proj = tmp_path / "uncompiled_proj"
    (proj / "target").mkdir(parents=True)
    manifest = {
        "metadata": {"adapter_type": "postgres"},
        "nodes": {
            "model.demo.compiled_model": {
                "unique_id": "model.demo.compiled_model",
                "name": "compiled_model",
                "package_name": "demo",
                "database": "db",
                "schema": "public",
                "columns": {"id": {"name": "id", "description": "pk"}},
                "raw_code": "select id from raw_things",
                "compiled_code": "select id from raw_things",
                "depends_on": {"nodes": []},
                "config": {"materialized": "table"},
            },
            "model.demo.uncompiled_model": {
                "unique_id": "model.demo.uncompiled_model",
                "name": "uncompiled_model",
                "package_name": "demo",
                "database": "db",
                "schema": "public",
                "columns": {"id": {"name": "id", "description": "pk"}},
                "raw_code": "select id from raw_things",
                "compiled_code": "",
                "depends_on": {"nodes": []},
                "config": {"materialized": "table"},
            },
        },
        "sources": {},
    }
    (proj / "target" / "manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    out = tmp_path / "uncompiled_payload"
    result = generate(proj, out_dir=out, project_name="uncompiled")
    assert result.ok
    summary = result.summary

    # One of two models is omitted => the summary must NOT claim zero skips.
    assert summary["column_lineage_skipped"] != 0
    assert summary["column_lineage_skipped"] == 1
    assert summary["column_lineage_uncompiled"] == 1
    meta = _read_json(out / "f2dc-data.json")["columnLineageMeta"]
    assert meta["skipped"] == 1
    assert meta["uncompiled"] == 1


# ---------------------------------------------------------------------------
# Branding
# ---------------------------------------------------------------------------

BANNED = (
    "dbt docs",
    "dbt-docs",
    "dbdocs",
    "segment.io",
    "powered by",
    "getdbt.com",
)


def test_no_upstream_branding_in_generated_artifacts(demo_payload) -> None:
    _, out, _ = demo_payload
    for f in out.rglob("*"):
        if not f.is_file() or f.suffix not in {".json", ".gz"}:
            continue
        raw = f.read_bytes()
        if f.suffix == ".gz":
            raw = gzip.decompress(raw)
        text = raw.decode("utf-8", errors="ignore").lower()
        for bad in BANNED:
            assert bad not in text, f"{f.name} leaked {bad!r}"

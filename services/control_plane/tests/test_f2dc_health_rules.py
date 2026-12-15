"""Unit tests for the f2dc health-check rules (manifest dicts in, findings out)."""

from __future__ import annotations

from app.f2dc_engine import health as h


def _model(name, folders=(), parents=(), path=None, **extra):
    uid = f"model.proj.{name}"
    node = {
        "unique_id": uid,
        "name": name,
        "fqn": ["proj", *folders, name],
        "path": path if path is not None else "/".join([*folders, f"{name}.sql"]),
        "depends_on": {"nodes": list(parents)},
        "config": {"materialized": extra.pop("materialized", "table")},
    }
    node.update(extra)
    return uid, node


def _source(source_name, table, **extra):
    uid = f"source.proj.{source_name}.{table}"
    node = {"unique_id": uid, "source_name": source_name, "name": table, **extra}
    return uid, node


def _manifest(nodes=(), sources=(), exposures=()):
    return {
        "nodes": dict(nodes),
        "sources": dict(sources),
        "exposures": dict(exposures),
    }


def _ids(findings, rule):
    return {f["node"] for f in findings if f["rule"] == rule}


def _run(rule, manifest):
    return rule(h.ManifestGraph(manifest))


# -- layer detection ---------------------------------------------------------


def test_layer_comes_from_fqn_folders_not_name_prefix():
    layer = h.ManifestGraph.layer
    assert layer({"name": "orders", "fqn": ["p", "staging", "orders"]}) == "staging"
    assert layer({"name": "x", "fqn": ["p", "marts", "finance", "x"]}) == "marts"
    assert layer({"name": "x", "fqn": ["p", "intermediate", "x"]}) == "intermediate"
    assert layer({"name": "x", "fqn": ["p", "stg", "x"]}) == "staging"
    assert layer({"name": "x", "fqn": ["p", "int", "x"]}) == "intermediate"
    assert layer({"name": "x", "fqn": ["p", "mart", "x"]}) == "marts"
    # A prefix alone no longer decides the layer.
    assert layer({"name": "stg_orders", "fqn": ["p", "stg_orders"]}) == "other"


def test_model_naming_conventions_fires_on_wrong_prefix_in_layer_folder():
    m = _manifest(
        nodes=[
            _model("orders", folders=("staging",)),
            _model("stg_customers", folders=("staging",)),
            _model("revenue", folders=("marts",)),
            _model("fct_sales", folders=("marts",)),
            _model("dim_dates", folders=("marts",)),
            _model("int_joined", folders=("intermediate",)),
            _model("misc", folders=("utils",)),
        ]
    )
    flagged = _ids(_run(h.model_naming_conventions, m), "model_naming_conventions")
    # Marts follow the platform convention <source>_<entity>: no prefix required.
    assert flagged == {"model.proj.orders"}


def test_model_directories_flags_layer_folder_not_named_after_layer():
    m = _manifest(
        nodes=[
            _model("stg_a", folders=("staging",)),
            _model("stg_b", folders=("stg",)),
            _model("stg_c"),  # prefix only, no layer folder: "other", not flagged
        ]
    )
    flagged = _ids(_run(h.model_directories, m), "model_directories")
    assert flagged == {"model.proj.stg_b"}


# -- downstream_models_dependent_on_source ------------------------------------


def test_downstream_dependent_on_source_checks_direct_parents_only():
    src_uid, src = _source("raw", "orders")
    stg_uid, stg = _model("stg_orders", folders=("staging",), parents=[src_uid])
    mart_uid, mart = _model("fct_orders", folders=("marts",), parents=[stg_uid])
    bad_uid, bad = _model("fct_raw", folders=("marts",), parents=[src_uid])
    m = _manifest(nodes=[(stg_uid, stg), (mart_uid, mart), (bad_uid, bad)], sources=[(src_uid, src)])
    findings = _run(h.downstream_models_dependent_on_source, m)
    assert _ids(findings, "downstream_models_dependent_on_source") == {bad_uid}
    assert findings[0]["message"] == (
        "A non-staging model selects from a source — route it through a staging model."
    )


# -- other rules ported to upstream semantics --------------------------------


def test_staging_rules_ignore_source_parents_and_use_folder_layer():
    src_uid, src = _source("raw", "orders")
    a_uid, a = _model("stg_a", folders=("staging",), parents=[src_uid])
    b_uid, b = _model("stg_b", folders=("staging",), parents=[a_uid])
    i_uid, i = _model("int_x", folders=("intermediate",), parents=[a_uid])
    c_uid, c = _model("stg_c", folders=("staging",), parents=[i_uid])
    m = _manifest(nodes=[(a_uid, a), (b_uid, b), (i_uid, i), (c_uid, c)], sources=[(src_uid, src)])
    assert _ids(_run(h.staging_dependent_on_staging, m), "staging_dependent_on_staging") == {b_uid}
    assert _ids(
        _run(h.staging_dependent_on_marts_or_intermediate, m),
        "staging_dependent_on_marts_or_intermediate",
    ) == {c_uid}


def test_direct_join_to_source_needs_model_and_source_parent():
    src_uid, src = _source("raw", "orders")
    a_uid, a = _model("stg_a", folders=("staging",), parents=[src_uid])
    b_uid, b = _model("stg_b", folders=("staging",), parents=[a_uid, src_uid])
    m = _manifest(nodes=[(a_uid, a), (b_uid, b)], sources=[(src_uid, src)])
    assert _ids(_run(h.direct_join_to_source, m), "direct_join_to_source") == {b_uid}


def test_missing_primary_key_tests_flags_untested_models_and_accepts_any_pk_test():
    a_uid, a = _model("a")
    b_uid, b = _model("b")
    c_uid, c = _model("c")
    tests = {
        "test.proj.unique_b_id": {
            "attached_node": b_uid,
            "test_metadata": {"name": "unique"},
            "depends_on": {"nodes": [b_uid]},
        },
        "test.proj.accepted_values_c_x": {
            "attached_node": c_uid,
            "test_metadata": {"name": "accepted_values"},
            "depends_on": {"nodes": [c_uid]},
        },
    }
    m = _manifest(nodes=[(a_uid, a), (b_uid, b), (c_uid, c), *tests.items()])
    assert _ids(_run(h.missing_primary_key_tests, m), "missing_primary_key_tests") == {a_uid, c_uid}


def test_source_freshness_needs_loaded_at_field_and_threshold():
    ok_uid, ok = _source(
        "raw", "a", loaded_at_field="_loaded", freshness={"warn_after": {"count": 1, "period": "day"}}
    )
    no_field_uid, no_field = _source("raw", "b", freshness={"warn_after": {"count": 1}})
    no_count_uid, no_count = _source(
        "raw", "c", loaded_at_field="_loaded", freshness={"warn_after": {"count": None}}
    )
    m = _manifest(sources=[(ok_uid, ok), (no_field_uid, no_field), (no_count_uid, no_count)])
    flagged = _ids(_run(h.missing_source_freshness, m), "missing_source_freshness")
    assert flagged == {no_field_uid, no_count_uid}


def test_source_documentation_rules_read_manifest_source_entries():
    a_uid, a = _source("raw", "a", description="", source_description="")
    b_uid, b = _source("raw", "b", description="Table B", source_description="")
    c_uid, c = _source("crm", "c", description="", source_description="CRM")
    m = _manifest(sources=[(a_uid, a), (b_uid, b), (c_uid, c)])
    assert _ids(_run(h.undocumented_source_tables, m), "undocumented_source_tables") == {a_uid, c_uid}
    assert _ids(_run(h.undocumented_sources, m), "undocumented_sources") == {"source.raw"}


def test_source_fanout_and_unused_sources():
    s_uid, s = _source("raw", "a")
    u_uid, u = _source("raw", "unused")
    x_uid, x = _model("stg_x", folders=("staging",), parents=[s_uid])
    y_uid, y = _model("stg_y", folders=("staging",), parents=[s_uid])
    # A test on a source is not usage: the source is still unused.
    t_uid = "test.proj.not_null_unused_id"
    t = {
        "unique_id": t_uid,
        "resource_type": "test",
        "name": "not_null_unused_id",
        "depends_on": {"nodes": [u_uid]},
        "fqn": ["proj", "not_null_unused_id"],
    }
    m = _manifest(nodes=[(x_uid, x), (y_uid, y), (t_uid, t)], sources=[(s_uid, s), (u_uid, u)])
    graph = h.ManifestGraph(m)
    assert graph.children(u_uid) == [t_uid]
    assert _ids(h.source_fanout(graph), "source_fanout") == {s_uid}
    assert _ids(h.unused_sources(graph), "unused_sources") == {u_uid}


def test_rejoining_of_upstream_concepts_flags_the_redundant_middle_model():
    a_uid, a = _model("a")
    b_uid, b = _model("b", parents=["model.proj.a"])
    c_uid, c = _model("c", parents=["model.proj.a", "model.proj.b"])
    m = _manifest(nodes=[(a_uid, a), (b_uid, b), (c_uid, c)])
    assert _ids(_run(h.rejoining_of_upstream_concepts, m), "rejoining_of_upstream_concepts") == {b_uid}


def test_too_many_joins_uses_threshold():
    parents = [f"model.proj.p{i}" for i in range(7)]
    nodes = [_model(f"p{i}") for i in range(7)] + [_model("wide", parents=parents)]
    m = _manifest(nodes=nodes)
    assert _ids(_run(h.too_many_joins, m), "too_many_joins") == {"model.proj.wide"}


def test_chained_view_depth_counts_the_model_itself():
    nodes = [_model("v0", materialized="view")]
    for i in range(1, 4):
        nodes.append(_model(f"v{i}", parents=[f"model.proj.v{i-1}"], materialized="view"))
    m = _manifest(nodes=nodes)
    assert _ids(_run(h.chained_view_dependencies, m), "chained_view_dependencies") == {
        "model.proj.v3"
    }


def test_hard_coded_references_ignores_ref_source_and_ctes():
    ok_uid, ok = _model(
        "ok",
        raw_code="with x as (select * from {{ ref('a') }}) select * from x "
        "join {{ source('raw', 'b') }} using (id)",
    )
    bad_uid, bad = _model("bad", raw_code="select * from analytics.raw.orders")
    m = _manifest(nodes=[(ok_uid, ok), (bad_uid, bad)])
    assert _ids(_run(h.hard_coded_references, m), "hard_coded_references") == {bad_uid}


def test_access_reads_config_first_and_defaults_protected():
    access = h.ManifestGraph.access
    assert access({"config": {"access": "PUBLIC"}, "access": "protected"}) == "public"
    assert access({}) == "protected"


def test_documentation_coverage_project_finding():
    a = _model("a", description="doc")
    b = _model("b")
    findings = _run(h.documentation_coverage, _manifest(nodes=[a, b]))
    assert findings[0]["node"] == "project"
    assert "50.0%" in findings[0]["message"]


def test_analyzer_includes_too_many_joins_and_checked_denominators():
    s_uid, s = _source("raw", "a")
    m = _manifest(nodes=[_model("a", parents=[s_uid])], sources=[(s_uid, s)])
    dims = h.DimensionAnalyzer(m).analyze()
    assert dims["modeling"]["checked"] == 2
    assert dims["testing"]["checked"] == 1
    assert h.too_many_joins in h.DIMENSION_RULES["modeling"]


def test_source_directories_accepts_staging_and_sources_folders():
    def src(name, path):
        uid = f"source.proj.{name}.t"
        return uid, {"unique_id": uid, "resource_type": "source", "name": "t",
                     "source_name": name, "path": path, "fqn": ["proj", name, "t"]}

    m = _manifest()
    for uid, node in (src("a", "models/sources/_raw_a__sources.yml"),
                      src("b", "models/staging/_b__sources.yml"),
                      src("c", "models/raw/_c__sources.yml")):
        m["sources"][uid] = node
    flagged = _ids(_run(h.source_directories, m), "source_directories")
    assert flagged == {"source.proj.c.t"}

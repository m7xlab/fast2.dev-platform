"""f2dc generation orchestrator — the single public entry point of the engine.

Reverse-engineered from ``dbdocs.site.builder.ReportBuilder`` (MIT,
datnguye/dbt-docs).

``build_data()`` assembles the ONE data dict — ``metadata``, ``nodes``,
``lineage``, ``columnLineage``, ``columnLineageMeta``, ``erd``,
``tree.byDatabase``, ``readme``, ``health`` — and ``generate()`` emits:

    f2dc-data.json        plain-JSON debug dump of the dict
    f2dc-data.json.gz     the external payload (gzip, mtime=0, deterministic)
    api/v1/…              the static REST tree (see _write_api)

The payload is NEVER inlined into any HTML — the SPA (our React
``routes/catalog/``) fetches it from ``/api/f2dc/projects/<n>/data``. All
serialization goes through the one deterministic :func:`_serialize`.

Every extraction step is fail-soft: a missing catalog.json, an unparseable
model or an empty ERD degrades the corresponding section instead of failing
the build. Only a missing/unreadable manifest.json is fatal.
"""

from __future__ import annotations

import gzip
import json
import logging
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .api_schema import SCHEMA_FILES
from .artifacts import adapter_type, load_artifacts
from .column_lineage import ColumnLineageExtractor
from .agent import build_agent_docs
from .erd import build_erd
from .graph import LineageGraph
from .health import HealthCheckExtractor
from .nodes import build_nodes
from .tree import build_tree
from .utils import F2DC_VERSION, json_bytes, resolve_target_dir

_log = logging.getLogger("control_plane.f2dc_engine.generate")

#: Characters forbidden in a filesystem path segment — guard unique_ids before
#: writing them as filenames under api/v1/nodes/.
_UNSAFE_ID_CHARS = frozenset("/\\")

#: Views the SPA exposes in addition to per-node pages (summary accounting so
#: the "pages-equivalent" number matches the old static-site page count).
_VIEWS = ("overview", "lineage", "erd", "columns")


@dataclass
class GenerateResult:
    """Outcome of a single ``generate`` call (same shape as f2dq's)."""

    ok: bool
    project: str
    project_dir: Path
    out_dir: Path
    written: dict[str, int] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)
    duration_seconds: float = 0.0
    error: Optional[str] = None
    manifest_error: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "project": self.project,
            "project_dir": str(self.project_dir),
            "out_dir": str(self.out_dir),
            "written": dict(self.written),
            "summary": self.summary,
            "duration_seconds": self.duration_seconds,
            "error": self.error,
            "manifest_error": self.manifest_error,
        }


# ---------------------------------------------------------------------------
# Data-dict helpers
# ---------------------------------------------------------------------------


def _counts(manifest: dict) -> dict[str, int]:
    """Count every dbt resource type present in the manifest."""
    counts: dict[str, int] = {}
    for unique_id in manifest.get("nodes") or {}:
        rtype = str(unique_id).split(".")[0]
        counts[rtype] = counts.get(rtype, 0) + 1
    for attr, label in (
        ("sources", "source"),
        ("exposures", "exposure"),
        ("metrics", "metric"),
        ("semantic_models", "semantic_model"),
        ("saved_queries", "saved_query"),
        ("unit_tests", "unit_test"),
    ):
        collection = manifest.get(attr) or {}
        if collection:
            counts[label] = counts.get(label, 0) + len(collection)
    return counts


def _invert_column_lineage(column_lineage: dict) -> dict:
    """Invert the upstream map into a downstream (impact) map.

    Each key ``"<node>.<column>"`` maps to a list of upstream refs; the inverse
    answers "which downstream columns depend on this one?".
    """
    children: dict = {}
    for key, upstream_refs in column_lineage.items():
        owner_node, owner_col = str(key).rsplit(".", 1)
        for ref in upstream_refs or []:
            upstream_key = f"{ref['node']}.{ref['column']}"
            children.setdefault(upstream_key, []).append(
                {"node": owner_node, "column": owner_col}
            )
    return children


def _index_column_lineage(column_lineage: dict) -> dict:
    """Group the flat ``{unique_id}.{column}`` map by node id."""
    by_node: dict = {}
    for key, upstream in column_lineage.items():
        node_id = str(key).rsplit(".", 1)[0]
        by_node.setdefault(node_id, {})[key] = upstream
    return by_node


def _read_readme(project_dir: Path) -> str:
    """The project README markdown (rendered on the overview), or ``""``.

    Fail-soft — a bad README must never sink generate.
    """
    for candidate in (project_dir / "README.md", project_dir / "readme.md"):
        try:
            return candidate.read_text(encoding="utf-8")
        except OSError:
            continue
    return ""


def _serialize(value: Any) -> bytes:
    """Serialize *value* to compact, deterministic JSON bytes.

    ``sort_keys=True`` and compact separators keep the output stable across
    runs; non-JSON-native types are stringified.
    """
    return json.dumps(
        value, separators=(",", ":"), sort_keys=True, default=str
    ).encode("utf-8")


# ---------------------------------------------------------------------------
# build_data / generate
# ---------------------------------------------------------------------------


def build_data(
    project_dir: "str | Path",
    *,
    project_name: "str | None" = None,
    erd_enabled: bool = True,
) -> dict:
    """Build the full data dict (the ONE payload) for one dbt project.

    ``erd_enabled=False`` skips the entity-relationship diagram: the payload
    carries an empty ``erd`` and ``metadata.erd_enabled = False`` so the
    viewer hides the ERD sections.
    """
    project = Path(project_dir).resolve()
    target = resolve_target_dir(project)
    name = project_name or project.name

    manifest, catalog = load_artifacts(target)
    nodes = build_nodes(manifest, catalog)
    tree = build_tree(nodes)
    graph = LineageGraph(manifest, node_ids=set(nodes)).build()
    erd = (
        build_erd(manifest, catalog, target)
        if erd_enabled
        else {"nodes": [], "edges": [], "algo": "off", "algos": [], "failed_algos": []}
    )

    dialect = adapter_type(target)
    cl_extractor = ColumnLineageExtractor(manifest, catalog, dialect=dialect)
    column_lineage = cl_extractor.extract()

    health = HealthCheckExtractor(
        target / "run_results.json", manifest, config={}
    ).extract()

    data: dict = {
        "metadata": {
            "project_name": name,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            "adapter_type": dialect or "",
            "dialect": dialect or "",
            "erd_algo": erd.get("algo") or "none",
            "erd_enabled": erd_enabled,
            "erd_algos": erd.get("algos") or [],
            "erd_failed_algos": erd.get("failed_algos") or [],
            "engine_version": F2DC_VERSION,
            "versioned": False,
            "counts": _counts(manifest),
        },
        "nodes": nodes,
        "lineage": graph,
        "columnLineage": column_lineage,
        "columnLineageMeta": {
            "skipped": cl_extractor.skipped,
            "uncompiled": cl_extractor.skipped_uncompiled,
            "unparsed": cl_extractor.skipped_unparsed,
            "no_columns": cl_extractor.skipped_no_columns,
        },
        "erd": {"nodes": erd.get("nodes") or [], "edges": erd.get("edges") or []},
        "tree": {"byDatabase": tree},
        "readme": _read_readme(project),
        "health": health,
    }
    data["agent"] = build_agent_docs(manifest, data, target / "run_results.json")
    return data


def generate(
    project_dir: "str | Path",
    out_dir: "str | Path | None" = None,
    *,
    project_name: "str | None" = None,
    build_info: "dict[str, Any] | None" = None,
    erd_enabled: bool = True,
) -> GenerateResult:
    """Build the f2dc payload + REST tree for one dbt project.

    Writes ``f2dc-data.json``, ``f2dc-data.json.gz`` and ``api/v1/`` into
    *out_dir* (default ``<project>/target/f2dc``). The directory is re-created
    on every build. Returns a :class:`GenerateResult` with the same summary
    keys the old static-site builder produced (``models``, ``nodes``,
    ``lineage_edges``, ``column_lineage_edges``, ``erd_edges``, ``skips``…)
    plus ``pages_equivalent``.
    """
    started = time.monotonic()
    project = Path(project_dir).resolve()
    target = resolve_target_dir(project)
    out = Path(out_dir) if out_dir else project / "target" / "f2dc"
    name = project_name or project.name

    try:
        data = build_data(project, project_name=name, erd_enabled=erd_enabled)
    except FileNotFoundError as exc:
        return GenerateResult(
            ok=False,
            project=name,
            project_dir=project,
            out_dir=out,
            manifest_error=str(exc),
            error=f"manifest_error: {exc}",
            duration_seconds=time.monotonic() - started,
        )

    # ---- output dir ------------------------------------------------------
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    (out / "api" / "v1").mkdir(parents=True)

    written: dict[str, int] = {}
    agent_docs = data.pop("agent", {})
    payload = _serialize(data)
    for filename, blob in (
        ("f2dc-data.json", payload),
        ("f2dc-data.json.gz", gzip.compress(payload, mtime=0)),
    ):
        (out / filename).write_bytes(blob)
        written[filename] = len(blob)

    api_files = _write_api(out, data, agent_docs)
    written.update(api_files)

    nodes = data["nodes"]
    lineage = data["lineage"]
    column_lineage = data["columnLineage"]
    cl_meta = data["columnLineageMeta"]
    erd = data["erd"]
    summary: dict[str, Any] = {
        "site_dir": str(out),
        "pages_equivalent": len(nodes) + len(_VIEWS),
        "models": sum(1 for uid in nodes if str(uid).startswith("model.")),
        "nodes": len(nodes),
        "lineage_edges": len(lineage.get("edges") or []),
        "column_lineage_edges": len(column_lineage),
        "column_lineage_skipped": cl_meta.get("skipped", 0),
        "column_lineage_uncompiled": cl_meta.get("uncompiled", 0),
        "column_lineage_unparsed": cl_meta.get("unparsed", 0),
        "column_lineage_no_columns": cl_meta.get("no_columns", 0),
        "erd_edges": len(erd.get("edges") or []),
        "erd_algo": data["metadata"].get("erd_algo") or "none",
        "erd_enabled": erd_enabled,
        "adapter_type": data["metadata"].get("adapter_type") or "",
        "files": len(written),
    }
    if build_info:
        summary.update(build_info)

    duration = time.monotonic() - started
    _log.info(
        "f2dc generate ok: %s (%s nodes, %s column-lineage edges, %s erd edges)",
        out,
        len(nodes),
        len(column_lineage),
        len(erd.get("edges") or []),
    )
    return GenerateResult(
        ok=True,
        project=name,
        project_dir=project,
        out_dir=out,
        written=written,
        summary=summary,
        duration_seconds=duration,
    )


# ---------------------------------------------------------------------------
# Static REST tree (api/v1/) — ported from dbdocs' _write_api
# ---------------------------------------------------------------------------


def _write_api(out: Path, data: dict, agent_docs: "dict | None" = None) -> dict[str, int]:
    """Write the static ``api/v1/`` tree from the already-assembled data dict.

    Layout::

        api/v1/schema/*.json             — JSON Schemas for each doc type
        api/v1/index.json                — entry-point: metadata + node stubs
        api/v1/nodes/<id>.json           — one file per node, self-contained
        api/v1/lineage.json              — the full node-level lineage graph
        api/v1/health.json               — the health-check section
        api/v1/column-lineage.json       — whole-graph column lineage
        api/v1/{brief,tests,semantic,erd}.json — agent documents (see agent.py)

    Unique_ids containing path-separator characters (``/`` or ``\\``) are
    skipped with a warning — path-traversal guard.
    """
    api_dir = out / "api" / "v1"
    nodes_dir = api_dir / "nodes"
    schema_dir = api_dir / "schema"
    nodes_dir.mkdir(parents=True, exist_ok=True)
    schema_dir.mkdir(parents=True, exist_ok=True)

    written: dict[str, int] = {}

    def _write(path: Path, doc: Any) -> None:
        blob = _serialize(doc)
        path.write_bytes(blob)
        written[str(path.relative_to(out))] = len(blob)

    for filename, schema in SCHEMA_FILES.items():
        _write(schema_dir / filename, schema)

    lineage = data.get("lineage", {})
    raw_column_lineage = data.get("columnLineage", {})
    column_lineage_meta = data.get("columnLineageMeta", {})
    column_lineage_by_node = _index_column_lineage(raw_column_lineage)
    inverted_column_lineage = _invert_column_lineage(raw_column_lineage)
    column_referenced_by_node = _index_column_lineage(inverted_column_lineage)
    nodes = data.get("nodes", {})
    metadata = data.get("metadata", {})

    node_stubs = []
    for node_id, node_record in nodes.items():
        if _UNSAFE_ID_CHARS.intersection(str(node_id)):
            _log.warning("api/v1: skipping node %r — id contains an unsafe character.", node_id)
            continue

        node_stubs.append(
            {
                "$schema": "schema/node.schema.json",
                "id": node_id,
                "name": node_record.get("name", ""),
                "label": node_record.get("label", ""),
                "resource_type": node_record.get("resource_type", ""),
                "database": node_record.get("database", ""),
                "schema": node_record.get("schema", ""),
                "description": node_record.get("description", ""),
                "node_url": f"nodes/{node_id}.json",
            }
        )

        enriched = {
            "$schema": "../schema/node.schema.json",
            **node_record,
            "depends_on": (lineage.get("parents") or {}).get(node_id, []),
            "referenced_by": (lineage.get("children") or {}).get(node_id, []),
            "columnLineage": column_lineage_by_node.get(node_id, {}),
            "column_referenced_by": column_referenced_by_node.get(node_id, {}),
        }
        _write(nodes_dir / f"{node_id}.json", enriched)

    _write(
        api_dir / "index.json",
        {
            "$schema": "schema/index.schema.json",
            "metadata": metadata,
            "counts": metadata.get("counts", {}),
            "generated_at": metadata.get("generated_at", ""),
            "nodes": node_stubs,
        },
    )
    _write(
        api_dir / "lineage.json",
        {"$schema": "schema/lineage.schema.json", **lineage},
    )
    _write(
        api_dir / "health.json",
        {"$schema": "schema/health.schema.json", **data.get("health", {})},
    )
    _write(
        api_dir / "column-lineage.json",
        {
            "$schema": "schema/column-lineage.schema.json",
            "skipped": column_lineage_meta.get("skipped", 0),
            "edges": raw_column_lineage,
            "children": inverted_column_lineage,
        },
    )
    for doc_name, doc in (agent_docs or {}).items():
        _write(api_dir / f"{doc_name}.json", {"$schema": f"schema/{doc_name}.schema.json", **doc})
    return written

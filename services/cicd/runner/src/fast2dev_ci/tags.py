"""Map changed files to the DAGs that have to be (re)deployed and tested.

Single-DAG projects always yield ``["__single__"]``. For ``DYNAMIC_DAG`` projects
the changed models/macros/tests are resolved to dbt tags through the manifest
and matched against each DAG's ``DBT_TAGS`` in ``dynamic_dag_config.yml``.
"""
from __future__ import annotations

import os
from typing import Any, Iterable

from .util import info

SINGLE = "__single__"


def structural_files(vars_file: str) -> set[str]:
    return {"dynamic_dag_config.yml", "dbt_project.yml", "packages.yml", vars_file}


def collect_tags(manifest: dict[str, Any], changed_rel: Iterable[str]) -> set[str]:
    nodes = manifest.get("nodes", {})
    file_tags: dict[str, list[str]] = {}
    node_tags: dict[str, list[str]] = {}
    macro_users: dict[str, list[str]] = {}
    macro_files: dict[str, str] = {}
    test_targets: dict[str, list[str]] = {}

    for node_id, node in nodes.items():
        rel = node.get("original_file_path", "")
        tags = node.get("tags", [])
        node_tags[node_id] = tags
        rtype = node.get("resource_type", "")
        if rtype in ("model", "seed", "snapshot"):
            file_tags[rel] = tags
        elif rtype == "test":
            test_targets.setdefault(rel, []).extend(node.get("depends_on", {}).get("nodes", []))
        for macro_id in node.get("depends_on", {}).get("macros", []):
            macro_users.setdefault(macro_id, []).append(node_id)
    for macro_id, macro in manifest.get("macros", {}).items():
        if macro.get("original_file_path"):
            macro_files[macro["original_file_path"]] = macro_id

    collected: set[str] = set()
    for rel in changed_rel:
        if rel in file_tags:
            collected.update(file_tags[rel])
        elif rel in macro_files:
            for user in macro_users.get(macro_files[rel], []):
                collected.update(node_tags.get(user, []))
        elif rel in test_targets:
            for target in test_targets[rel]:
                collected.update(node_tags.get(target, []))
    return collected


def match_dags(
    *,
    dynamic: bool,
    dynamic_config: dict[str, Any] | None,
    changed_rel: list[str],
    manifest: dict[str, Any] | None,
    vars_file: str = "dbt_airflow_variables.yml",
) -> list[str]:
    if not changed_rel:
        return []
    if not dynamic:
        return [SINGLE]
    dags: dict[str, Any] = (dynamic_config or {}).get("dags") or {}
    if not dags:
        info("DYNAMIC_DAG=True but dynamic_dag_config.yml defines no dags")
        return []
    if any(os.path.basename(f) in structural_files(vars_file) and "/" not in f for f in changed_rel):
        info("structural file changed: every DAG of the project is affected")
        return list(dags)
    if manifest is None:
        return list(dags)
    tags = collect_tags(manifest, changed_rel)
    info(f"tags of changed resources: {sorted(tags) or 'none'}")
    return [name for name, cfg in dags.items() if set((cfg or {}).get("DBT_TAGS") or []) & tags]

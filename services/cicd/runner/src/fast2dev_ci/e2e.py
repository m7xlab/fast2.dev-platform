"""PR end-to-end steps: run the deployed e2e DAGs, label and clean the test data."""
from __future__ import annotations

import json
import os
import uuid

from . import e2e_settings, warehouse
from .airflow.client import Airflow
from .airflow.plan import Context, DagSpec, e2e_levels
from .project import Project
from .util import CIError, bullet, error, info, ok, print_table, run, section, warn


def _report_failed_tasks(airflow: Airflow, dag_id: str, run_id: str) -> None:
    tasks = airflow.failed_tasks(dag_id, run_id)
    if not tasks:
        info(f"{dag_id}: no failed task instances reported")
        return
    error(f"{dag_id}: failed tasks")
    for t in tasks:
        note = "" if t.get("start_date") else " (never started, check worker/executor logs)"
        bullet(f"{t.get('task_id')}: {t.get('state')}, try {t.get('try_number')}{note}")


def run_dags(specs: list[DagSpec], ctx: Context, timeout: int) -> None:
    """Run DAGs level by level in DEPENDS_ON / E2E_DEPENDS_ON order.

    Every DAG of a level runs before the level is judged, so one failure does not
    hide the others; the next level starts only when the previous one succeeded.
    """
    if not specs:
        info("no e2e DAGs to run")
        return
    levels, ignored = e2e_levels(specs)
    for item in ignored:
        warn(f"dependency {item} is not part of this e2e run, ignored")
    for no, level in enumerate(levels, 1):
        bullet(f"level {no}/{len(levels)}: {', '.join(s.name for s in level)}")
    airflow = Airflow()
    run_id = f"e2e_{ctx.revision[:7]}_{uuid.uuid4().hex[:8]}"
    failed: list[str] = []
    rows: list[tuple[str, str, str]] = []
    for no, level in enumerate(levels, 1):
        section(f"e2e level {no}/{len(levels)}: {', '.join(s.dag_id for s in level)}")
        # One DAG at a time: the lab worker has a single Celery pool, and
        # parallel dbt DAGs starve `celery inspect ping` so kubelet kills it.
        for spec in level:
            airflow.wait_for_dag(spec.dag_id)
            for old in airflow.fail_active_runs(spec.dag_id):
                warn(f"{spec.dag_id}: stopped run {old} left by an older pipeline run")
            airflow.unpause(spec.dag_id)
            airflow.trigger(spec.dag_id, run_id)
            state = airflow.wait_for_run(spec.dag_id, run_id, timeout)
            rows.append((spec.dag_id, f"level {no}", state))
            if state != "success":
                failed.append(f"{spec.dag_id} ({state})")
                _report_failed_tasks(airflow, spec.dag_id, run_id)
        if failed:
            error(f"level {no} failed, later levels were not started")
            break
    if rows:
        print_table(("dag", "level", "result"), rows)
    if failed:
        raise CIError("e2e DAG runs failed: " + ", ".join(failed))
    ok(f"{len(rows)} e2e DAG run(s) succeeded")


def _matched_tags(project: Project, specs: list[DagSpec]) -> list[str]:
    config = project.dynamic_config() or {}
    dags = config.get("dags") or {}
    tags: set[str] = set()
    for spec in specs:
        tags.update((dags.get(spec.name) or {}).get("DBT_TAGS") or [])
    return sorted(tags)


def _datasets_from_manifest(manifest: dict, tags: list[str]) -> tuple[list[str], str]:
    """Schema/database pairs for model+seed nodes, optionally filtered by DAG tags."""
    wanted = set(tags)
    schemas: set[str] = set()
    databases: set[str] = set()
    for node in (manifest.get("nodes") or {}).values():
        if node.get("resource_type") not in ("model", "seed"):
            continue
        if wanted and not (wanted & set(node.get("tags") or [])):
            continue
        if node.get("schema"):
            schemas.add(str(node["schema"]))
        if node.get("database"):
            databases.add(str(node["database"]))
    return sorted(schemas), next(iter(sorted(databases)), "")


def label_datasets(project: Project, specs: list[DagSpec], key: str, value: str) -> None:
    """BigQuery only: label e2e datasets so they are easy to find and expire."""
    dwh = warehouse.platform()
    if dwh != "bigquery":
        info(f"dataset labelling is BigQuery only; skipping for {dwh}")
        return
    warehouse.prepare()
    section(f"label e2e datasets of {project.name}")
    project.drop_quality_packages()
    target = str(specs[0].values.get("TARGET", "test")) if specs else "test"
    tags = _matched_tags(project, specs) if project.is_dynamic() else []
    # Do not use dbt_bq_dataset_label_add.sh: its one-line sed on
    # `macro-paths: [...]` leaves an empty path (and `mkdir ''`) when the
    # YAML is a block list or the sed misses. add_macro always writes under
    # macros/f2d_ci/.
    project.add_macro("generate_schema_labels.sql")
    project.deps()
    if not (project.path / "target" / "manifest.json").exists():
        project.dbt("compile", "--target", target, label="dbt compile")
    datasets, database = _datasets_from_manifest(project.manifest(), tags)
    if not datasets:
        info("no datasets to label")
        return
    info(f"labeling {len(datasets)} dataset(s) in {database}: {', '.join(datasets)}")
    env = {"DBT_PROFILES_DIR": str(project.path)}
    for dataset in datasets:
        args = json.dumps({"dataset_name": dataset, "project": database, "key": key, "value": value})
        run(
            ["dbt", "run-operation", "update_dataset_labels", "--args", args, "--target", target],
            cwd=project.path,
            env=env,
            check=False,
            label=f"label {dataset}",
        )


def clean_data(project: Project, specs: list[DagSpec]) -> None:
    """Drop the e2e schemas/datasets (and table samples) built by the e2e DAG runs."""
    warehouse.prepare()
    section(f"clean e2e data of {project.name}")
    project.drop_quality_packages()
    project.add_macro("cleanup_dbt_dataset.sql")
    project.deps()
    target = str(specs[0].values.get("TARGET", "test")) if specs else "test"
    args: dict = {"dry_run": False}
    if project.is_dynamic():
        args["tags"] = _matched_tags(project, specs)
    env = {"GIT_BRANCH": str(specs[0].values.get("GIT_BRANCH", "")) if specs else ""}
    run(["dbt", "run-operation", "cleanup_dbt_dataset", "--args", json.dumps(args), "--target", target],
        cwd=project.path, env={**env, "DBT_PROFILES_DIR": str(project.path)})
    if specs and e2e_settings.use_tablesample(specs[0].values):
        section(f"drop e2e table samples of {project.name}")
        project.add_macro("create_tablesample_source.sql")
        run(
            ["dbt", "run-operation", "delete_samples_for_dataset", "--target", target],
            cwd=project.path,
            env={**env, "DBT_PROFILES_DIR": str(project.path)},
        )
        ok("e2e table samples dropped")
    section(f"drop e2e target datasets of {project.name}")
    project.add_macro("cleanup_e2e_target_datasets.sql")
    run(
        ["dbt", "run-operation", "cleanup_e2e_target_datasets", "--target", target],
        cwd=project.path,
        env={**env, "DBT_PROFILES_DIR": str(project.path)},
    )
    ok("e2e target datasets dropped")


def default_timeout() -> int:
    return int(os.environ.get("F2D_E2E_TIMEOUT_SECONDS", "5400"))

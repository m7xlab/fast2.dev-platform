"""Turn a project's ``dbt_airflow_variables.yml`` into the Airflow DAGs to deploy.

The plan is a pure function of the repo content and the pipeline context, so the
deploy, e2e-run and teardown steps can each rebuild it instead of passing state.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

from .. import e2e_settings
from ..project import Project, deep_merge
from ..tags import SINGLE
from ..util import CIError, as_bool, slugify, unique

E2E_TAGS = ["e2e", "review"]
E2E_DAG_MARKER = "__e2e__"
E2E_DISABLED = ("DATA_QUALITY", "USE_CONTROLLER", "DATAHUB_ENABLED")
E2E_DISABLED_IF_SET = ("AIRBYTE_REPLICATION_FLAG", "DBT_SOURCE")


@dataclass
class Context:
    env: str  # "prod" | "e2e"
    branch: str = ""
    revision: str = ""
    repo_url: str = ""
    run_id: str = ""

    @property
    def slug(self) -> str:
        return slugify(self.branch)

    @property
    def e2e(self) -> bool:
        return self.env == "e2e"


@dataclass
class DagSpec:
    name: str
    key: str
    dag_id: str
    values: dict[str, Any]

    @property
    def operator(self) -> str:
        return str(self.values.get("OPERATOR", "")).lower()

    @property
    def project_name(self) -> str:
        return str(self.values.get("DBT_PROJECT_NAME", ""))

    @property
    def wave(self) -> int:
        """Seeds first, snapshots last, everything else in between."""
        if as_bool(self.values.get("DBT_SEED")) and not as_bool(self.values.get("DBT_SNAPSHOT")):
            return 1
        if as_bool(self.values.get("DBT_SNAPSHOT")) and not as_bool(self.values.get("DBT_SEED")):
            return 3
        return 2

    @property
    def depends_on(self) -> list[str]:
        """DAG names from DEPENDS_ON and E2E_DEPENDS_ON (dynamic_dag_config.yml keys)."""
        return unique([*_as_list(self.values.get("DEPENDS_ON")), *_as_list(self.values.get("E2E_DEPENDS_ON"))])

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "key": self.key,
            "dag_id": self.dag_id,
            "operator": self.operator,
            "wave": self.wave,
            "depends_on": self.depends_on,
        }


def e2e_levels(specs: list[DagSpec]) -> tuple[list[list[DagSpec]], list[str]]:
    """Group DAGs into levels that respect DEPENDS_ON/E2E_DEPENDS_ON.

    Dependencies on DAGs outside this run are dropped (and reported). Without any
    declared dependency the legacy order is used: seeds, models, snapshots. Snapshot
    DAGs without declared dependencies always run after the other DAGs.
    """
    by_name = {s.name: s for s in specs}
    ignored: list[str] = []
    deps: dict[str, set[str]] = {}
    for spec in specs:
        kept = set()
        for dep in spec.depends_on:
            if dep in by_name and dep != spec.name:
                kept.add(dep)
            else:
                ignored.append(f"{spec.name} -> {dep}")
        deps[spec.name] = kept
    if not any(deps.values()):
        for spec in specs:
            deps[spec.name] = {o.name for o in specs if o.wave < spec.wave}
    else:
        for spec in specs:
            if spec.wave == 3 and not deps[spec.name]:
                deps[spec.name] = {o.name for o in specs if o.wave != 3}
    levels: list[list[DagSpec]] = []
    done: set[str] = set()
    remaining = [s.name for s in specs]
    while remaining:
        ready = [n for n in remaining if deps[n] <= done]
        if not ready:
            raise CIError("circular DEPENDS_ON / E2E_DEPENDS_ON between DAGs: " + ", ".join(remaining))
        levels.append([by_name[n] for n in ready])
        done.update(ready)
        remaining = [n for n in remaining if n not in done]
    return levels, ignored


def gitlink(repo_url: str) -> str:
    name, token = os.environ.get("PRIVATE_ACCESS_NAME"), os.environ.get("PRIVATE_ACCESS_TOKEN")
    if not (name and token and repo_url):
        raise CIError("GITLINK_SECRET is missing and cannot be built (need PRIVATE_ACCESS_NAME/TOKEN and repo_url)")
    parsed = urlparse(repo_url)
    path = parsed.path.rstrip("/")
    if not path.endswith(".git"):
        path += ".git"
    return f"https://{name}:{token}@{parsed.netloc}{path}"


def e2e_tags(project_name: str, ctx: Context) -> list[str]:
    """E2E DAGs replace the production tags so they never match production filters."""
    return unique([t for t in (*E2E_TAGS, project_name, ctx.slug) if t])


def _as_list(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if v not in (None, "")]
    return [str(value)]


def _e2e_schedule(now: datetime | None = None) -> str:
    """A daily cron six hours ahead: unpausing the e2e DAG must not start a scheduled run."""
    at = (now or datetime.now(timezone.utc)) + timedelta(hours=6)
    return f"{at.minute} {at.hour} * * *"


def _secret_key(key: str) -> str:
    """Airflow only masks variables whose key contains 'secret'."""
    return key if "secret" in key.lower() else f"{key}_SECRET"


def _inject_platform(values: dict[str, Any], ctx: Context) -> None:
    if not values.get("GITLINK_SECRET"):
        values["GITLINK_SECRET"] = gitlink(ctx.repo_url or values.get("GIT_URL", ""))
    for name in ("SECRET_PACKAGE_REPO_TOKEN_NAME", "SECRET_DBT_PACKAGE_REPO_TOKEN"):
        if os.environ.get(name):
            values[name] = os.environ[name]
    if not ctx.e2e:
        for name in ("DATAHUB_GMS_URL", "DATAHUB_GMS_TOKEN"):
            if not values.get(name) and os.environ.get(name):
                values[name] = os.environ[name]
    if str(values.get("OPERATOR", "")).lower() == "gke" and os.environ.get("GCP_SA_SECRET"):
        values["SA_SECRET"] = os.environ["GCP_SA_SECRET"]


def _apply_e2e(values: dict[str, Any], ctx: Context, schedule: str) -> dict[str, Any]:
    out = dict(values)
    slug = ctx.slug
    original_dag_id = str(out.get("DAG_ID", ""))
    out["DAG_ID"] = f"{original_dag_id}{E2E_DAG_MARKER}{slug}"
    out["MANIFEST_NAME"] = f"{out.get('MANIFEST_NAME', '')}_{slug}"
    out["DAG_TAG"] = e2e_tags(str(out.get("DBT_PROJECT_NAME") or ""), ctx)
    out["TARGET"] = os.environ.get("DBT_E2E_TARGET", "test")
    out["GIT_BRANCH"] = ctx.branch
    out["BRANCH_SLUG"] = slug
    out["DAG_SCHEDULE_INTERVAL"] = schedule
    for name in E2E_DISABLED:
        out[name] = "False"
    for name in E2E_DISABLED_IF_SET:
        if name in out:
            out[name] = "False"
    if str(out.get("OPERATOR", "")).lower() == "api":
        out["DBT_WORKLOAD_API_CONNECTION_ID"] = f"{original_dag_id.lower()}_{slug.lower()}"
        out["NAMESPACE"] = f"{out.get('NAMESPACE', '')}_{slug.lower()}"
    out.update(e2e_settings.resolved(out))
    return out


def build(project: Project, ctx: Context, only: list[str] | None = None, now: datetime | None = None) -> list[DagSpec]:
    root, base = project.load_vars()
    values = dict(base)
    _inject_platform(values, ctx)
    schedule = _e2e_schedule(now)
    if ctx.e2e:
        values = _apply_e2e(values, ctx, schedule)
    else:
        values = e2e_settings.production_values(values)

    if not as_bool(values.get("DYNAMIC_DAG")):
        key = _secret_key(f"{root}_{ctx.slug}" if ctx.e2e else root)
        return [DagSpec(SINGLE, key, str(values["DAG_ID"]), values)]

    config = project.dynamic_config()
    if not config or not config.get("dags"):
        raise CIError(f"{project.name}: DYNAMIC_DAG is True but dynamic_dag_config.yml has no dags")
    project_name = str(values.get("DBT_PROJECT_NAME") or project.name)
    operator = str(values.get("OPERATOR", "k8s")).lower()
    base_dag_id = str(base.get("DAG_ID", project_name))
    specs = []
    for name, overrides in config["dags"].items():
        if only is not None and name not in only:
            continue
        merged = deep_merge(values, overrides or {})
        if ctx.e2e:
            for flag in (*E2E_DISABLED, *E2E_DISABLED_IF_SET):
                merged[flag] = "False"
            merged["DAG_SCHEDULE_INTERVAL"] = schedule
            merged["DAG_ID"] = f"{operator}_operator_{project_name}_{name}{E2E_DAG_MARKER}{ctx.slug}"
            merged["MANIFEST_NAME"] = f"{project_name}_manifest_{ctx.slug}"
            merged["DAG_TAG"] = e2e_tags(project_name, ctx)
            key = f"{root}_{name.upper()}_{ctx.slug}"
        else:
            merged = e2e_settings.production_values(merged)
            merged["DAG_ID"] = str((overrides or {}).get("DAG_ID") or f"{base_dag_id}_{name}")
            key = f"{root}_{name.upper()}"
        specs.append(DagSpec(name, _secret_key(key), merged["DAG_ID"], merged))
    return specs

"""Deploy a project's DAGs to in-cluster Airflow (git DAG repo backend) and undo it.

DAG repo layout (what the operator templates expect under /opt/airflow/dags/repo):
  dags/<project>/<MANIFEST_NAME>.json     compiled dbt manifest
  dags/<project>/<DAG_ID>.py              rendered DAG
  dags/dbt/<project>[_<branch slug>]/     project copy (bash operator only)
"""
from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path

from .. import e2e_settings, warehouse
from ..gitops import DagRepo
from ..project import DBT_QUALITY_EXCLUDE, Project
from ..util import CIError, as_bool, bullet, info, run, section, warn
from . import dags
from .client import Airflow
from .plan import Context, DagSpec

SCRIPTS = Path(__file__).parent / "scripts"


def _manifest_rel(spec: DagSpec, project: Project) -> str:
    return f"dags/{spec.project_name or project.name}/{spec.values['MANIFEST_NAME']}.json"


def _dag_rel(spec: DagSpec, project: Project) -> str:
    return f"dags/{project.name}/{spec.dag_id}.py"


def _bash_rel(spec: DagSpec, project: Project, ctx: Context) -> str:
    name = spec.project_name or project.name
    return f"dags/dbt/{name}_{ctx.slug}" if ctx.e2e else f"dags/dbt/{name}"


def keep_quality(project: Project, ctx: Context, values: dict) -> bool:
    if ctx.e2e:
        return e2e_settings.force_quality(project, values)
    return as_bool(values.get("DATA_QUALITY"))


def compile_manifest(project: Project, ctx: Context, values: dict) -> Path:
    section(f"dbt compile {project.name} ({ctx.env})")
    target = str(values.get("TARGET") or ("test" if ctx.e2e else "")) or None
    target_args = ["--target", target] if target else []
    quality = keep_quality(project, ctx, values)
    if not quality:
        project.drop_quality_packages()
    project.dbt("clean", "--quiet", check=False)
    project.deps()
    if ctx.e2e and quality:
        project.dbt(
            "run",
            "--select",
            *DBT_QUALITY_EXCLUDE,
            "--empty",
            "--quiet",
            *target_args,
            check=False,
        )
    project.dbt("seed", "--quiet", *target_args)
    project.dbt(
        "compile",
        "--exclude",
        "resource_type:test",
        *(DBT_QUALITY_EXCLUDE if quality else ()),
        *target_args,
    )
    if ctx.e2e and e2e_settings.use_tablesample(values):
        project.add_macro("create_tablesample_source.sql")
        project.dbt("run-operation", "create_samples_for_dataset", "--args", '{"percent_sample": 1}', *target_args)
    manifest = project.path / "target" / "manifest.json"
    if not manifest.exists():
        raise CIError(f"{project.name}: dbt compile did not produce target/manifest.json")
    return manifest


def _api_service_env(spec: DagSpec, ctx: Context) -> dict[str, str]:
    v = spec.values
    # e2e/PR/CI only: small requests, no limits (cluster is request-starved).
    # Prod is main-merge only — keep the existing 2000m/4Gi stamp.
    if ctx.e2e:
        workers, max_requests, cpu_request, memory_request = "1", "5", "300m", "512Mi"
        cpu_limit = memory_limit = ""
    else:
        workers, max_requests, cpu_request, memory_request = "10", "45", "2000m", "4Gi"
        cpu_limit, memory_limit = cpu_request, memory_request
    return {
        "DBT_PROJECT_NAME": spec.project_name,
        "DBT_REPO_NAME": str(v.get("DBT_PROJECT_DIRECTORY", "")),
        "GIT_BRANCH": str(v.get("GIT_BRANCH", "")),
        "GITLINK_SECRET": str(v.get("GITLINK_SECRET", "")),
        "SECRET_DBT_PACKAGE_REPO_TOKEN": str(v.get("SECRET_DBT_PACKAGE_REPO_TOKEN", "")),
        "SECRET_PACKAGE_REPO_TOKEN_NAME": str(v.get("SECRET_PACKAGE_REPO_TOKEN_NAME", "")),
        "HTTPS_ENABLED": "false",
        "PHASE_ENVIRONMENT": ctx.env,
        "WORKER_NUM": workers,
        "MAX_REQUESTS": max_requests,
        "CPU_REQUEST": cpu_request,
        "MEMORY_REQUEST": memory_request,
        # Empty string overrides any inherited CPU_LIMIT/MEMORY_LIMIT in the runner pod.
        "CPU_LIMIT": cpu_limit,
        "MEMORY_LIMIT": memory_limit,
        "APP_VERSION": ctx.revision[:7],
    }


def _read_env_file(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text().splitlines():
        m = re.match(r"^\s*(?:export\s+)?([A-Z0-9_]+)=['\"]?(.*?)['\"]?\s*$", line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def deploy_api_service(spec: DagSpec, ctx: Context) -> None:
    section(f"dbt API service for {spec.dag_id}")
    env = _api_service_env(spec, ctx)
    with tempfile.TemporaryDirectory() as tmp:
        run(["bash", str(SCRIPTS / "deploy_dbt_api_service.sh")], cwd=tmp, env=env)
        env_file = Path(tmp) / f"{env['DBT_PROJECT_NAME']}_{env['APP_VERSION'] or 'deploy'}_env.sh"
        if not env_file.exists():
            raise CIError("deploy_dbt_api_service.sh did not write its env file")
        result = _read_env_file(env_file)
    for key in ("DBT_WORKLOAD_API_CONNECTION_ID", "DBT_WORKLOAD_API_RELEASE"):
        if result.get(key):
            spec.values[key] = result[key]


def deploy(project: Project, specs: list[DagSpec], ctx: Context, workdir: Path) -> None:
    if not specs:
        info(f"{project.name}: nothing to deploy")
        return
    warehouse.prepare()
    if ctx.e2e:
        section(f"E2E settings  ·  {project.name}")
        for line in e2e_settings.describe(specs[0].values):
            bullet(line)
        kept, reason = e2e_settings.quality_decision(project, specs[0].values)
        bullet(("f2dq kept for E2E: " if kept else "f2dq removed for E2E: ") + reason)
    # e2e keeps f2dq only when the project uses it in code or sets DATA_QUALITY_FORCE_E2E; prod keeps
    # it when DATA_QUALITY is on, because the DAG's f2dq_quality_checks task needs the package.
    if not keep_quality(project, ctx, specs[0].values):
        project.drop_quality_packages()
    pristine = workdir / "pristine" / project.name
    if any(s.operator == "bash" for s in specs):
        shutil.rmtree(pristine, ignore_errors=True)
        shutil.copytree(project.path, pristine, ignore=shutil.ignore_patterns(".git", "target", "dbt_packages", "logs"))
    manifest = compile_manifest(project, ctx, specs[0].values)

    airflow = Airflow()
    section(f"Airflow variables for {project.name}")
    for spec in specs:
        if spec.operator == "api":
            deploy_api_service(spec, ctx)
        airflow.upsert_variable(spec.key, spec.values)

    section(f"publish {project.name} to the DAG repository")
    repo = DagRepo(workdir).clone()
    for spec in specs:
        repo.write(_manifest_rel(spec, project), manifest)
        rendered = workdir / "rendered" / f"{spec.dag_id}.py"
        rendered.parent.mkdir(parents=True, exist_ok=True)
        rendered.write_text(dags.render(spec, ctx.revision[:7] or "dev", ctx.run_id))
        repo.write(_dag_rel(spec, project), rendered)
        if spec.operator == "bash":
            repo.write(_bash_rel(spec, project, ctx), pristine)
    repo.push(f"{ctx.env}: {project.name} @ {ctx.revision[:7]} ({', '.join(s.dag_id for s in specs)})")


def teardown(project: Project, specs: list[DagSpec], ctx: Context, workdir: Path) -> list[str]:
    """Remove e2e DAGs, variables, manifests and API services. Collects errors instead of stopping.

    Secrets (``BASH_SECRETS_*``) are deleted only after every DAG is paused and idle —
    never while Airflow workers can still ``Variable.get`` mid-run / mid-retry.
    """
    errors: list[str] = []
    if not specs:
        return errors
    airflow = Airflow()
    # 1) Stop new scheduling and wait for in-flight work before ripping out secrets.
    for spec in specs:
        try:
            airflow.pause(spec.dag_id)
            airflow.wait_until_idle(spec.dag_id)
        except CIError as exc:
            warn(f"{spec.dag_id}: idle-wait before teardown: {exc}")
            errors.append(f"{spec.dag_id}: idle-wait: {exc}")
    # 2) Drop DAG files from the git-synced repo (parser will stop loading them).
    try:
        repo = DagRepo(workdir).clone()
        for spec in specs:
            repo.remove(_dag_rel(spec, project))
            repo.remove(_manifest_rel(spec, project))
            if spec.operator == "bash":
                repo.remove(_bash_rel(spec, project, ctx))
        repo.push(f"e2e cleanup: {project.name} ({ctx.branch})")
    except CIError as exc:
        errors.append(f"DAG repo cleanup: {exc}")
    # 3) Remove Airflow metadata + variables only after idle (and repo cleanup attempted).
    for spec in specs:
        try:
            if spec.operator == "api":
                stored = airflow.get_variable(spec.key) or {}
                env = {**_api_service_env(spec, ctx), "DBT_WORKLOAD_API_RELEASE": str(stored.get("DBT_WORKLOAD_API_RELEASE", ""))}
                if env["DBT_WORKLOAD_API_RELEASE"]:
                    with tempfile.TemporaryDirectory() as tmp:
                        run(["bash", str(SCRIPTS / "delete_dbt_api_service.sh")], cwd=tmp, env=env)
            airflow.delete_dag(spec.dag_id)
            airflow.delete_variable(spec.key)
        except CIError as exc:
            warn(str(exc))
            errors.append(f"{spec.dag_id}: {exc}")
    return errors

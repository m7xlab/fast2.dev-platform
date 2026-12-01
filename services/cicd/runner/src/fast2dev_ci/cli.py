"""``fast2dev-ci`` command line: one subcommand per WorkflowTemplate step."""
from __future__ import annotations

import os
import sys
from functools import wraps
from pathlib import Path

import click

from . import __version__, checks, e2e, gitops, notify, publish, supersede, tags
from .airflow import deploy as airflow_deploy
from .airflow import plan as airflow_plan
from .project import load, vars_file_name
from .util import CIError, bullet, error, info, section, skip, tooling_banner, write_output

REPO = Path(os.environ.get("F2D_REPO_DIR", "/work/src"))
WORK = Path(os.environ.get("F2D_WORK_DIR", "/work"))


def handled(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except CIError as exc:
            error(str(exc))
            sys.exit(1)

    return wrapper


def _ctx(env: str, branch: str, revision: str, repo_url: str, run_id: str) -> airflow_plan.Context:
    if branch:
        # dbt profiles name the e2e dataset/schema after env_var('GIT_BRANCH')
        os.environ["GIT_BRANCH"] = branch
    return airflow_plan.Context(env=env, branch=branch, revision=revision, repo_url=repo_url, run_id=run_id)


def _only(dags: str) -> list[str] | None:
    """``--dags`` is the JSON list emitted by ``fast2dev-ci tags``; ``__single__`` means no filter."""
    import json

    names = json.loads(dags) if dags else []
    return None if not names or tags.SINGLE in names else names


repo_option = click.option("--repo", type=click.Path(path_type=Path), default=REPO, show_default=True)
project_option = click.option("--project", required=True, help="dbt project folder name")
ctx_options = [
    click.option("--branch", default=""),
    click.option("--revision", required=True),
    click.option("--repo-url", default=""),
    click.option("--run-id", default=""),
]


def with_ctx(fn):
    for opt in reversed(ctx_options):
        fn = opt(fn)
    return fn


@click.group()
@click.version_option(__version__)
def main() -> None:
    """fast2.dev dbt CI/CD steps."""


@main.command()
@repo_option
@click.option("--repo-url", required=True)
@click.option("--revision", required=True)
@click.option("--mode", type=click.Choice(["branch", "pr", "main"]), required=True)
@click.option("--base-ref", default="", help="PR target branch")
@click.option("--before-sha", default="", help="push 'before' commit")
@click.option("--all-projects", default="false", help="treat every dbt project as changed")
@handled
def prepare(repo: Path, repo_url: str, revision: str, mode: str, base_ref: str, before_sha: str, all_projects: str) -> None:
    """Clone the data repo and record which dbt projects changed."""
    tooling_banner()
    gitops.checkout(repo_url, revision, repo, base_ref=base_ref, before_sha=before_sha)
    changes = gitops.detect(repo, mode, revision, base_ref, before_sha, all_projects=all_projects.lower() == "true")
    changes.save(repo)
    write_output("projects", changes.projects)


@main.group()
def lint() -> None:
    """Static checks."""


@lint.command("yaml")
@repo_option
@project_option
@handled
def lint_yaml(repo: Path, project: str) -> None:
    checks.yaml_lint(load(repo, project))


@lint.command("sql")
@repo_option
@project_option
@handled
def lint_sql(repo: Path, project: str) -> None:
    files = [f.split("/", 1)[1] for f in gitops.Changes.load(repo).lint_files_for(project)]
    checks.sql_lint(load(repo, project), files)


@main.command()
@repo_option
@project_option
@click.option("--target", default="test")
@handled
def quality(repo: Path, project: str, target: str) -> None:
    """dbt-bouncer on the parsed manifest."""
    checks.dbt_quality(load(repo, project), target)


@main.command("tags")
@repo_option
@project_option
@click.option("--target", default="test", help="dbt target for parsing; empty = profile default")
@handled
def tags_cmd(repo: Path, project: str, target: str) -> None:
    """Emit the DAGs affected by the change as output 'dags' (JSON list, [] = skip)."""
    proj = load(repo, project)
    changed = [f.split("/", 1)[1] for f in gitops.Changes.load(repo).files_for(project)]
    dynamic = proj.is_dynamic()
    section(f"affected DAGs  ·  {project}")
    info(f"changed files: {len(changed)}")
    for rel in changed[:20]:
        bullet(rel)
    if len(changed) > 20:
        info(f"... and {len(changed) - 20} more")
    info("DAG mode: " + ("dynamic (dynamic_dag_config.yml, matched by tags)" if dynamic else "single DAG"))
    manifest = None
    if dynamic:
        from . import warehouse

        warehouse.prepare()
        proj.drop_quality_packages()
        proj.deps()
        proj.dbt("parse", *(["--target", target] if target else []))
        manifest = proj.manifest()
    matched = tags.match_dags(dynamic=dynamic, dynamic_config=proj.dynamic_config(), changed_rel=changed,
                              manifest=manifest, vars_file=vars_file_name())
    if not matched:
        info("no DAG is affected: deploy and E2E are skipped")
    elif matched == [tags.SINGLE]:
        info("the project DAG is affected: it is deployed and run in E2E")
    else:
        info(f"affected DAGs: {', '.join(matched)}")
    write_output("dags", matched)
    write_output("skip", "true" if not matched else "false")


@main.group()
def airflow() -> None:
    """Airflow deployment."""


@airflow.command("deploy")
@repo_option
@project_option
@with_ctx
@click.option("--env", "env_name", type=click.Choice(["e2e", "prod"]), required=True)
@click.option("--dags", default="", help="JSON list from 'fast2dev-ci tags'")
@handled
def airflow_deploy_cmd(repo, project, branch, revision, repo_url, run_id, env_name, dags) -> None:
    """Variables + manifest + DAG files for the project (e2e or prod)."""
    proj = load(repo, project)
    ctx = _ctx(env_name, branch, revision, repo_url, run_id)
    specs = airflow_plan.build(proj, ctx, only=_only(dags))
    airflow_deploy.deploy(proj, specs, ctx, WORK)
    write_output("deployment", [s.to_dict() for s in specs])


@main.group("e2e")
def e2e_group() -> None:
    """Pull request end-to-end steps."""


@e2e_group.command("run")
@repo_option
@project_option
@with_ctx
@click.option("--dags", default="")
@click.option("--timeout", type=int, default=None)
@handled
def e2e_run(repo, project, branch, revision, repo_url, run_id, dags, timeout) -> None:
    ctx = _ctx("e2e", branch, revision, repo_url, run_id)
    specs = airflow_plan.build(load(repo, project), ctx, only=_only(dags))
    e2e.run_dags(specs, ctx, timeout or e2e.default_timeout())


@e2e_group.command("label")
@repo_option
@project_option
@with_ctx
@click.option("--dags", default="")
@click.option("--key", default="fast2dev-e2e-environment")
@click.option("--value", default="e2e-test")
@handled
def e2e_label(repo, project, branch, revision, repo_url, run_id, dags, key, value) -> None:
    proj = load(repo, project)
    specs = airflow_plan.build(proj, _ctx("e2e", branch, revision, repo_url, run_id), only=_only(dags))
    e2e.label_datasets(proj, specs, key, value)


@e2e_group.command("teardown")
@repo_option
@click.option("--project", default="", help="dbt project; default: every project changed in the PR")
@with_ctx
@click.option("--base-ref", default="", help="PR target branch (used when --project is omitted)")
@click.option("--keep-data", is_flag=True, help="leave the e2e datasets in the warehouse")
@handled
def e2e_teardown(repo, project, branch, revision, repo_url, run_id, base_ref, keep_data) -> None:
    """Remove every e2e artefact of the branch. Safe to run repeatedly.

    Without --project it clones the repo itself, so it also works from an exit
    handler when the pipeline failed before (or during) checkout.

    When ``F2D_WORKFLOW_STATUS`` is set (Argo onExit), destructive cleanup runs
    only if the status is ``Succeeded``. Failed/Error workflows keep Airflow
    variables, published DAGs and warehouse datasets for troubleshooting.
    Manual runs without that env var still tear down (unchanged).
    """
    wf_status = (os.environ.get("F2D_WORKFLOW_STATUS") or "").strip()
    if wf_status and wf_status != "Succeeded":
        skip(
            f"skipping destructive e2e teardown (workflow status={wf_status}): "
            "keeping Airflow BASH_SECRETS_*, published DAGs and e2e datasets for debugging"
        )
        return
    ctx = _ctx("e2e", branch, revision, repo_url, run_id)
    if project:
        projects = [project]
    else:
        if not repo_url:
            raise CIError("--repo-url is required when --project is omitted")
        gitops.checkout(repo_url, revision, repo, base_ref=base_ref)
        projects = gitops.detect(repo, "pr", revision, base_ref).projects
    errors: list[str] = []
    for name in projects:
        try:
            proj = load(repo, name)
            specs = airflow_plan.build(proj, ctx)
        except CIError as exc:
            errors.append(f"{name}: {exc}")
            continue
        errors += [f"{name}: {e}" for e in airflow_deploy.teardown(proj, specs, ctx, WORK)]
        if not keep_data:
            try:
                e2e.clean_data(proj, specs)
            except CIError as exc:
                errors.append(f"{name}: data cleanup: {exc}")
    if errors:
        raise CIError("teardown incomplete: " + "; ".join(errors))


@main.command()
@repo_option
@project_option
@click.option("--previous-commit", required=True)
@handled
def refresh(repo: Path, project: str, previous_commit: str) -> None:
    """Full-refresh changed incremental models on main."""
    if previous_commit.strip("0") == "":
        skip("no previous commit (new branch) — incremental refresh omitted")
        return
    publish.refresh_incremental(load(repo, project), previous_commit)


@main.command()
@repo_option
@project_option
@handled
def governance(repo: Path, project: str) -> None:
    """Ingest dbt metadata into DataHub."""
    publish.datahub_ingest(load(repo, project))


@main.command("console-sync")
@repo_option
@project_option
@click.option("--revision", required=True)
@click.option("--branch", default="main")
@handled
def console_sync(repo: Path, project: str, revision: str, branch: str) -> None:
    """Refresh the console catalog (f2dc) and quality (f2dq) for the project."""
    publish.console_sync(load(repo, project), revision, branch)


@main.command("notify")
@click.option("--status", required=True)
@click.option("--failures", default="")
@click.option("--url", default="")
def notify_cmd(status: str, failures: str, url: str) -> None:
    """Exit-handler summary; exits 1 when the pipeline did not succeed."""
    if not notify.summarize(status, failures, url):
        sys.exit(1)


@main.command("supersede")
@click.option("--namespace", required=True)
@click.option("--self-name", required=True, help="{{workflow.name}} of this run")
@click.option("--pipeline", type=click.Choice(["branch", "pr"]), required=True)
@click.option("--project", default="", help="repository lock label")
@click.option("--branch-label", default="")
@handled
def supersede_cmd(namespace: str, self_name: str, pipeline: str, project: str, branch_label: str) -> None:
    """Stop older active runs of the same branch so only the newest commit is checked."""
    supersede.supersede(namespace, self_name, pipeline, project, branch_label)


if __name__ == "__main__":
    main()

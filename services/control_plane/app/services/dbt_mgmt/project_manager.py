"""Async ``ProjectManager`` — reads/writes dbt projects in the data-model repo.

This module is the *contract* ``app/routers/dbt_manage.py`` calls. It was
ported from the removed legacy dbt-mgmt API and reworked in Phase 1 of the dbt Project Management rebuild to fix four
defects of the first port:

1. **File aliases** — variables live in ``dbt_airflow_variables.yml`` (with
   ``k8s_dbt_airflow_variables.yml`` / ``variables.yml`` legacy aliases); the
   old code read/wrote a nonexistent ``variables.yml`` and created a bogus
   file. All lookups go through :mod:`app.services.dbt_mgmt.config_files`.
2. **Write/commit split** — edits were written to the read clone
   (``/tmp/cpl_dbt_projects/dbt_projects``) but committed from a different
   scratch clone, so the pushed branch did not contain them. Every write now
   goes through :meth:`_commit_files`, which writes AND commits in the same
   clone.
3. **Owner locations** — the owner lives at ``models.<project>.+meta.owner``
   (``dbt_project.yml``) and ``DAG_OWNER`` (``dbt_airflow_variables.yml``),
   not ``vars.owner``.
4. **Comment destruction** — ``yaml.safe_dump`` rewrote whole documents and
   dropped the heavy comment blocks. All YAML writes use the ruamel
   round-trip helpers in :mod:`app.services.dbt_mgmt.yaml_edit`.

Persistence model: reads come from the local clone of
``settings.data_model_repo_url`` (per-project directory inside it); writes
are staged in memory (drafts) and published as one commit on a
``cfg/...`` branch + PR — never direct to main.
"""
from __future__ import annotations

import asyncio
import logging
import re
import shutil
import time
from pathlib import Path
from typing import Any

from git import Repo
from minio import Minio

from app.services.shared.paths import safe_join, safe_name
from app.config import settings
from app.services.dbt_init.git import (
    branch_url,
    build_authed_url,
    create_pull_request,
)
from app.services.dbt_mgmt import config_files, drafts as drafts_store, pr_body, yaml_edit
from app.services.dbt_mgmt.rename import RenameError, rename_project_tree

logger = logging.getLogger("control_plane.dbt_mgmt")

# Project names become directory names and Git branch names; keep them tight.
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,254}$")
# Branch names the publish/rename endpoints accept.
_SAFE_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,200}$")

# Airflow variable file shape: {<AIRFLOW_VAR_NAME>: {KEY: value, ...}} —
# the parameter form edits the inner mapping.
AIRFLOW_VARS_ALIAS_FILE = "dbt_airflow_variables"


class DraftConflict(ValueError):
    """A staged draft is based on a file version that has changed in git."""


def derive_features(vars_map: dict[str, Any]) -> dict[str, bool]:
    """Feature chips for the project cards (legacy keys, real semantics)."""
    def truthy(key: str) -> bool:
        return str(vars_map.get(key, "")).strip().lower() in {"true", "1", "yes"}

    return {
        "dbt_source": truthy("DBT_SOURCE"),
        "dbt_seed": truthy("DBT_SEED"),
        "dbt_snapshot": truthy("DBT_SNAPSHOT"),
        "debug": truthy("DEBUG") or truthy("MODEL_DEBUG_LOG"),
        "airbyte_replication": truthy("AIRBYTE_REPLICATION_FLAG"),
        "governance": truthy("DATAHUB_ENABLED"),
        "data_quality": truthy("DATA_QUALITY"),
        "dynamic_dag": truthy("DYNAMIC_DAG"),
    }


class ProjectManager:
    """Faithful async port of the legacy ``ProjectManager`` (Phase 1 rework)."""

    def __init__(self, base_path: Path | str = "/tmp/cpl_dbt_projects"):
        self.base_path = Path(base_path)
        self.repo_url = str(settings.data_model_repo_url)
        self.repo_token = settings.group_access_token.get_secret_value()
        self.repo: Repo | None = None
        self.minio = Minio(
            settings.minio_endpoint,
            access_key=settings.minio_access_key,
            secret_key=settings.minio_secret_key.get_secret_value(),
            secure=True,
        )
        self._init_repo()

    # ------------------------------------------------------------------
    # repo plumbing
    # ------------------------------------------------------------------

    def _init_repo(self) -> None:
        """Clone the data-model repo, or open it if it already exists.

        Resilience: if DNS / auth / git remote is unreachable, log a warning
        and continue with ``self.repo = None``.
        """
        repo_path = self.base_path / "dbt_projects"
        try:
            if repo_path.exists():
                self.repo = Repo(str(repo_path))
                try:
                    self.repo.remotes.origin.pull()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("pull failed, continuing with local copy: %s", exc)
            else:
                repo_url_with_token = build_authed_url(self.repo_url, self.repo_token)
                self.repo = Repo.clone_from(repo_url_with_token, str(repo_path))
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "repo init failed (%s); continuing without a local clone. "
                "Endpoints that need the repo will return an empty result.",
                exc,
            )
            self.repo = None

    async def _run(self, fn, *args, **kwargs):
        return await asyncio.to_thread(fn, *args, **kwargs)

    def _project_dir(self, project_name: str) -> Path:
        return safe_join(self.base_path / "dbt_projects", safe_name(project_name))

    @staticmethod
    def _assert_safe_name(name: str) -> str:
        if not _SAFE_NAME.match(name):
            raise ValueError(f"invalid project name {name!r}: must match {_SAFE_NAME.pattern}")
        return name

    @staticmethod
    def _assert_safe_branch(branch: str) -> str:
        if not _SAFE_BRANCH.match(branch) or ".." in branch:
            raise ValueError(f"invalid branch name {branch!r}")
        return branch

    def _default_branch(self, repo: Repo) -> str:
        try:
            ref = repo.git.symbolic_ref("refs/remotes/origin/HEAD", short=True)
            return ref.rsplit("/", 1)[-1] or "main"
        except Exception:  # noqa: BLE001
            return "main"

    async def _open_repo_for_write(self, workdir: Path) -> Repo | None:
        """Open the data-model repo in a scratch workdir, or clone it.

        Mirrors the resilience pattern of ``_init_repo``: never raises —
        returns ``None`` when the remote is unreachable.
        """
        def _open() -> Repo | None:
            try:
                if (workdir / ".git").exists():
                    repo = Repo(str(workdir))
                    try:
                        repo.remotes.origin.fetch()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("scratch fetch failed: %s", exc)
                    return repo
                workdir.parent.mkdir(parents=True, exist_ok=True)
                url = build_authed_url(self.repo_url, self.repo_token)
                return Repo.clone_from(url, str(workdir))
            except Exception as exc:  # noqa: BLE001
                logger.warning("scratch repo open failed: %s", exc)
                return None

        return await self._run(_open)

    def _branch_url(self, branch: str) -> str | None:
        try:
            return branch_url(self.repo_url, branch)
        except Exception:  # noqa: BLE001
            return None

    async def _commit_files(
        self,
        project_name: str,
        files: dict[str, str],
        *,
        branch: str,
        message: str,
        base: str | None = None,
        create_pr: bool = True,
        git_add_all: bool = False,
        pr_summary: str = "",
        pr_kind: str = "config_change",
    ) -> dict[str, Any]:
        """Write ``files`` (name → text) into the write clone, commit, push, PR.

        Writes and the commit happen in the SAME clone (defect fix #2).
        Returns ``{"pushed", "branch", "branch_url", "sha", "pr", "warnings",
        "nothing_to_commit"}``.
        """
        workdir = self.base_path / "_scratch" / project_name
        repo = await self._open_repo_for_write(workdir)
        warnings: list[str] = []
        if repo is None:
            return {
                "pushed": False,
                "branch": branch,
                "branch_url": None,
                "sha": None,
                "pr": None,
                "nothing_to_commit": False,
                "warnings": ["GitLab/Git remote unreachable — changes were not pushed"],
            }

        def _do() -> dict[str, Any]:
            base_branch = base or self._default_branch(repo)
            repo.git.checkout("-B", branch, f"origin/{base_branch}")
            for rel_name, body in files.items():
                target = workdir / project_name / rel_name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(body, encoding="utf-8")
            if git_add_all:
                repo.git.add(A=True)
            else:
                paths = [f"{project_name}/{rel}" for rel in files]
                if paths:
                    repo.git.add(*paths)
            if not repo.is_dirty() and not repo.untracked_files:
                return {"nothing_to_commit": True, "sha": None}
            with repo.config_writer(config_level="repository") as cw:
                cw.set_value("user", "name", "DBT_Manage_Agent")
                cw.set_value("user", "email", "admin@fast2.dev")
            repo.git.commit("-m", message)
            repo.git.push("origin", branch, set_upstream=True)
            return {"nothing_to_commit": False, "sha": repo.head.commit.hexsha}

        result = await self._run(_do)
        if result.get("nothing_to_commit"):
            return {
                "pushed": False,
                "branch": branch,
                "branch_url": self._branch_url(branch),
                "sha": None,
                "pr": None,
                "nothing_to_commit": True,
                "warnings": ["Nothing to commit — the staged edits match HEAD"],
            }

        pr_payload = None
        if create_pr:
            base_branch = base or "main"
            try:
                base_branch = await self._run(lambda: self._default_branch(repo))
            except Exception:  # noqa: BLE001
                pass
            built = await pr_body.build(
                pr_body.PrContext(
                    kind=pr_kind,
                    project=project_name,
                    summary=pr_summary or f"{message} (project `{project_name}`).",
                    files=[f"{project_name}/{rel}" for rel in files],
                    branch=branch,
                    title=message,
                ),
                workdir,
            )
            if built.warning:
                warnings.append(built.warning)
            pr_payload = await self._run(
                lambda: create_pull_request(
                    self.repo_url,
                    self.repo_token,
                    base=base_branch,
                    head=branch,
                    title=message,
                    body=built.body,
                )
            )
            if pr_payload and not pr_payload.get("created"):
                warnings.append(
                    f"branch pushed but PR was not created: {pr_payload.get('error')}"
                )
        return {
            "pushed": True,
            "branch": branch,
            "branch_url": self._branch_url(branch),
            "sha": result.get("sha"),
            "pr": pr_payload,
            "nothing_to_commit": False,
            "warnings": warnings,
        }

    # ------------------------------------------------------------------
    # reads
    # ------------------------------------------------------------------

    def get_project_dates(self, relative_path: str) -> tuple[str | None, str | None]:
        """(created, modified) for a project directory inside the repo."""
        if self.repo is None:
            return None, None
        try:
            created = self.repo.git.log(
                "--format=%aI", "--diff-filter=A", "--", relative_path
            ).splitlines()
            modified = self.repo.git.log(
                "--format=%aI", "-n", "1", "--", relative_path
            ).splitlines()
            return (created[-1] if created else None, modified[0] if modified else None)
        except Exception:  # noqa: BLE001
            return None, None

    def last_commit(self, relative_path: str) -> dict[str, Any] | None:
        if self.repo is None:
            return None
        try:
            line = self.repo.git.log(
                "-1", "--format=%H|%aI|%an|%s", "--", relative_path
            ).strip()
            if not line:
                return None
            sha, date, author, subject = line.split("|", 3)
            return {"sha": sha, "date": date, "author": author, "subject": subject}
        except Exception:  # noqa: BLE001
            return None

    def _airflow_vars_doc(self, project_name: str) -> dict[str, Any]:
        """Parsed ``dbt_airflow_variables.yml`` (alias-aware) or ``{}``."""
        p = self._project_dir(project_name)
        path = config_files.resolve(p, AIRFLOW_VARS_ALIAS_FILE)
        if path is None:
            return {}
        import yaml

        with open(path, encoding="utf-8") as fh:
            doc = yaml.safe_load(fh) or {}
        return doc if isinstance(doc, dict) else {}

    @staticmethod
    def airflow_vars_inner(doc: dict[str, Any]) -> dict[str, Any]:
        """``{VAR_NAME: {...}}`` → the inner mapping (or the doc itself)."""
        if not doc:
            return {}
        first = next(iter(doc.values()))
        return first if isinstance(first, dict) else doc

    async def get_variables(self, project_name: str) -> dict[str, Any]:
        """Full parsed ``dbt_airflow_variables.yml`` doc (alias-aware)."""
        p = self._project_dir(project_name)

        def _read() -> dict[str, Any]:
            path = config_files.resolve(p, AIRFLOW_VARS_ALIAS_FILE)
            if path is None:
                return {}
            import yaml

            with open(path, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh) or {}
            return doc if isinstance(doc, dict) else {}

        return await self._run(_read)

    async def get_profiles(self, project_name: str) -> dict[str, Any]:
        """Parsed ``profiles.yml`` with credential values MASKED (v1 policy)."""
        p = self._project_dir(project_name)

        def _read() -> dict[str, Any]:
            view = config_files.read_file(p, "profiles")
            return view.parsed if isinstance(view.parsed, dict) else {}

        return await self._run(_read)

    async def get_airbyte_id(self, project_name: str) -> str | None:
        p = self._project_dir(project_name)
        path = p / "airbyte_connection_id.txt"
        if not path.exists():
            return None
        return await self._run(lambda: path.read_text().strip() or None)

    async def get_airflow_dag(self, project_name: str) -> str | None:
        p = self._project_dir(project_name)
        path = p / "airflow_dag_id.txt"
        if not path.exists():
            return None
        return await self._run(lambda: path.read_text().strip() or None)

    def get_owner(self, project_name: str) -> str | None:
        """Owner from ``models.<project>.+meta.owner``, then ``DAG_OWNER``."""
        p = self._project_dir(project_name)
        dbt_project = p / "dbt_project.yml"
        if dbt_project.is_file():
            import yaml

            with open(dbt_project, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh) or {}
            models = (doc.get("models") or {}) if isinstance(doc, dict) else {}
            for key in (project_name, *(models.keys() if isinstance(models, dict) else ())):
                entry = models.get(key) if isinstance(models, dict) else None
                if isinstance(entry, dict):
                    meta = entry.get("+meta")
                    if isinstance(meta, dict) and meta.get("owner"):
                        return str(meta["owner"])
        vars_inner = self.airflow_vars_inner(self._airflow_vars_doc(project_name))
        owner = vars_inner.get("DAG_OWNER")
        return str(owner) if owner else None

    async def get_status(self, project_name: str) -> dict[str, Any]:
        p = self._project_dir(project_name)
        return {
            "project_name": project_name,
            "exists": p.exists(),
        }

    async def get_info(self, project_name: str) -> dict[str, Any]:
        p = self._project_dir(project_name)
        if not p.exists():
            raise FileNotFoundError(project_name)
        dbt_yml = p / "dbt_project.yml"
        info: dict[str, Any] = {
            "project_name": project_name,
            "has_dbt_project_yml": dbt_yml.exists(),
            "path": str(p),
        }
        if dbt_yml.exists():
            import yaml

            def _read() -> dict:
                with open(dbt_yml, encoding="utf-8") as fh:
                    return yaml.safe_load(fh) or {}

            info["dbt_project"] = await self._run(_read)
        info["owner"] = self.get_owner(project_name)
        return info

    # counts (legacy file-counting contract, kept for compatibility)
    async def get_models_count(self, project_name: str) -> int:
        return await self._count_subdir(project_name, "models")

    async def get_seeds_count(self, project_name: str) -> int:
        return await self._count_subdir(project_name, "seeds")

    async def get_snapshots_count(self, project_name: str) -> int:
        return await self._count_subdir(project_name, "snapshots")

    async def get_tests_count(self, project_name: str) -> int:
        return await self._count_subdir(project_name, "tests")

    async def get_sources_count(self, project_name: str) -> int:
        p = self._project_dir(project_name) / "models" / "sources.yml"
        if not p.exists():
            return 0
        return 1

    async def _count_subdir(self, project_name: str, subdir: str) -> int:
        p = self._project_dir(project_name) / subdir
        if not p.exists():
            return 0
        return await self._run(
            lambda: sum(1 for _ in p.rglob("*") if _.is_file() and _.suffix in {".sql", ".csv"})
        )

    async def get_tasks(self, project_name: str) -> list[str]:
        p = self._project_dir(project_name) / "tasks.yml"
        if not p.exists():
            return []
        import yaml

        def _read() -> list[str]:
            with open(p, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh) or {}
            return list(doc.get("tasks", {}).keys())

        return await self._run(_read)

    async def get_packages(self, project_name: str) -> list[str]:
        p = self._project_dir(project_name) / "packages.yml"
        if not p.exists():
            return []
        import yaml

        def _read() -> list[str]:
            with open(p, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh) or {}
            return [
                pkg.get("package")
                for pkg in doc.get("packages", [])
                if isinstance(pkg, dict) and pkg.get("package")
            ]

        return await self._run(_read)

    def manifest_counts(self, project_name: str) -> dict[str, int] | None:
        """Counts from ``target/manifest.json`` (root-project nodes only)."""
        import json

        candidates: list[Path] = []
        try:
            from app.services.catalog.registry import manifest_path

            candidates.append(manifest_path(project_name))
        except Exception:  # noqa: BLE001
            pass
        candidates.append(self._project_dir(project_name) / "target" / "manifest.json")
        for path in candidates:
            try:
                if not path.is_file() or path.stat().st_size > 200 * 1024 * 1024:
                    continue
                manifest = json.loads(path.read_text(encoding="utf-8"))
                counts = {"models": 0, "seeds": 0, "snapshots": 0, "sources": 0, "tests": 0}
                by_type = {
                    "model": "models",
                    "seed": "seeds",
                    "snapshot": "snapshots",
                    "source": "sources",
                    "test": "tests",
                }
                for node in (manifest.get("nodes") or {}).values():
                    # Package content is not "the project's" (matches the
                    # f2dc catalog scoping decision in chart 0.1.69).
                    if node.get("package_name") not in (None, project_name):
                        continue
                    bucket = by_type.get(node.get("resource_type"))
                    if bucket:
                        counts[bucket] += 1
                return counts
            except Exception:  # noqa: BLE001
                continue
        return None

    # ------------------------------------------------------------------
    # Phase 1 — project cards / summary
    # ------------------------------------------------------------------

    async def list_projects(self) -> list[dict[str, Any]]:
        """Enriched project list for the /dbt/manage cards."""

        def _walk() -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            root = self.base_path / "dbt_projects"
            if not root.exists():
                return out
            for item in sorted(root.iterdir()):
                if not (item.is_dir() and (item / "dbt_project.yml").exists()):
                    continue
                rel = item.relative_to(root)
                name = item.name
                created, modified = self.get_project_dates(str(rel))
                vars_inner = self.airflow_vars_inner(self._airflow_vars_doc(name))
                out.append(
                    {
                        "project_name": name,
                        "path": str(rel),
                        "owner": self.get_owner(name),
                        "level": vars_inner.get("PROJECT_LEVEL"),
                        "created_at": created,
                        "last_modified": modified,
                        "features": derive_features(vars_inner),
                        "counts": self.manifest_counts(name),
                        "last_commit": self.last_commit(str(rel)),
                    }
                )
            return out

        return await self._run(_walk)

    async def summary(self, project_name: str) -> dict[str, Any]:
        """Detail aggregate: info block, DAGs, features, counts, files."""
        p = self._project_dir(project_name)
        if not p.exists():
            raise FileNotFoundError(project_name)

        def _build() -> dict[str, Any]:
            vars_doc = self._airflow_vars_doc(project_name)
            vars_inner = self.airflow_vars_inner(vars_doc)
            info_rows = [
                {"parameter": "Project level", "value": vars_inner.get("PROJECT_LEVEL")},
                {"parameter": "Owner", "value": self.get_owner(project_name)},
                {"parameter": "Airflow DAG", "value": vars_inner.get("DAG_ID")},
                {
                    "parameter": "Airflow DAG schedule interval",
                    "value": vars_inner.get("DAG_SCHEDULE_INTERVAL"),
                },
                {"parameter": "Airflow DAG tags", "value": vars_inner.get("DAG_TAG")},
                {
                    "parameter": "Airbyte workspace ID",
                    "value": vars_inner.get("AIRBYTE_WORKSPACE_ID"),
                },
                {
                    "parameter": "Airbyte connection ID",
                    "value": vars_inner.get("AIRBYTE_CONNECTION_ID"),
                },
                {
                    "parameter": "Data quality URL",
                    "value": f"/f2dq/{project_name}",
                    "link": True,
                },
                {
                    "parameter": "DBT Docs URL",
                    "value": f"/f2dc/{project_name}",
                    "link": True,
                },
                {
                    "parameter": "Repository URL",
                    "value": self.repo_url[:-4]
                    if self.repo_url.endswith(".git")
                    else self.repo_url,
                    "link": True,
                },
            ]

            dags: list[dict[str, Any]] = []
            dyn_path = config_files.resolve(p, "dynamic_dag_config")
            if dyn_path is not None:
                import yaml

                with open(dyn_path, encoding="utf-8") as fh:
                    dyn = yaml.safe_load(fh) or {}
                for key, entry in (dyn.get("dags") or {}).items():
                    if not isinstance(entry, dict):
                        continue
                    dags.append(
                        {
                            "key": key,
                            "dag_id": entry.get("DAG_ID"),
                            "description": entry.get("DAG_DESCRIPTION"),
                            "schedule": entry.get("DAG_SCHEDULE_INTERVAL"),
                            "tags": entry.get("DAG_TAG"),
                            "dbt_tags": entry.get("DBT_TAGS"),
                            "flags": {
                                k: entry.get(k)
                                for k in (
                                    "DBT_SEED",
                                    "DBT_SOURCE",
                                    "DBT_SNAPSHOT",
                                    "AIRBYTE_REPLICATION_FLAG",
                                )
                            },
                        }
                    )

            if not dags and vars_inner.get("DAG_ID"):
                dags.append(
                    {
                        "key": vars_inner.get("DAG_ID"),
                        "dag_id": vars_inner.get("DAG_ID"),
                        "description": vars_inner.get("DAG_DESCRIPTION"),
                        "schedule": vars_inner.get("DAG_SCHEDULE_INTERVAL"),
                        "tags": vars_inner.get("DAG_TAG"),
                        "dbt_tags": vars_inner.get("DBT_TAGS"),
                        "flags": {
                            k: vars_inner.get(k)
                            for k in (
                                "DBT_SEED",
                                "DBT_SOURCE",
                                "DBT_SNAPSHOT",
                                "AIRBYTE_REPLICATION_FLAG",
                            )
                        },
                    }
                )

            files = []
            for file_id in config_files.SPECS:
                path = config_files.resolve(p, file_id.file_id)
                files.append(
                    {
                        "file_id": file_id.file_id,
                        "filename": path.name if path else file_id.filename,
                        "present": path is not None,
                        "kind": file_id.kind,
                        "description": file_id.description,
                        "has_secrets": file_id.has_secrets,
                        "form": config_files.FORM_FOR.get(file_id.file_id),
                        "sha": config_files.content_sha(
                            path.read_text(encoding="utf-8")
                        )
                        if path
                        else None,
                    }
                )

            rel = project_name
            created, modified = self.get_project_dates(rel)
            return {
                "project_name": project_name,
                "path": str(p),
                "owner": self.get_owner(project_name),
                "level": vars_inner.get("PROJECT_LEVEL"),
                "features": derive_features(vars_inner),
                "counts": self.manifest_counts(project_name),
                "created_at": created,
                "last_modified": modified,
                "last_commit": self.last_commit(rel),
                "info": info_rows,
                "dags": dags,
                "files": files,
            }

        return await self._run(_build)

    # ------------------------------------------------------------------
    # Phase 1 — file reads / staged edits / publish
    # ------------------------------------------------------------------

    async def read_config_file(self, project_name: str, file_id: str) -> dict[str, Any]:
        p = self._project_dir(project_name)
        if not p.exists():
            raise FileNotFoundError(project_name)

        def _read() -> dict[str, Any]:
            return config_files.read_file(p, file_id).to_dict()

        return await self._run(_read)

    async def stage_edit(
        self,
        project_name: str,
        file_id: str,
        actor: str,
        *,
        patches: list[dict[str, Any]] | None = None,
        raw: str | None = None,
        base_sha: str | None = None,
        secret_ops: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Stage a draft edit; returns the resulting (masked) diff.

        ``secret_ops`` is the tri-state credential editor for files with
        secrets (``profiles.yml``): ``{path, action: keep|replace|clear,
        value?}``. Replacement values are write-only — they are never
        echoed back and every diff is masked (``config_files.mask_diff_lines``).
        """
        p = self._project_dir(project_name)
        if not p.exists():
            raise FileNotFoundError(project_name)
        await drafts_store.ensure_loaded(project_name, actor)

        def _stage() -> dict[str, Any]:
            view = config_files.read_file(p, file_id)
            if not view.present:
                raise FileNotFoundError(f"{file_id} not found for {project_name}")
            if not view.editable:
                raise ValueError(
                    f"{view.filename} is read-only in this release"
                )
            if patches is None and raw is None and not secret_ops:
                raise ValueError("provide 'patches', 'raw' or 'secrets'")
            if raw is not None and (patches is not None or secret_ops):
                raise ValueError("provide either 'raw' or 'patches'/'secrets', not both")
            if raw is not None and config_files.spec(file_id).has_secrets:
                raise ValueError(
                    "credential files cannot be replaced wholesale — "
                    "edit fields with 'patches' and credentials with 'secrets'"
                )

            current_raw = (config_files.resolve(p, file_id) or (p / view.filename)).read_text(
                encoding="utf-8"
            )
            current_sha = config_files.content_sha(current_raw)
            # Patches apply to the DRAFT when one exists, so consecutive
            # staged edits accumulate instead of clobbering each other.
            existing = drafts_store.get(project_name, actor, file_id)
            base_raw = existing.content if existing else current_raw
            expected_sha = existing.base_sha if existing else current_sha
            if base_sha is not None and base_sha != expected_sha:
                raise DraftConflict(
                    f"{view.filename} changed since it was loaded "
                    "(reload and re-apply the edit)"
                )
            if existing and existing.base_sha != current_sha:
                raise DraftConflict(
                    f"{view.filename} changed on the server since the draft "
                    "was staged (discard the draft and reload)"
                )

            spec = config_files.spec(file_id)
            if patches is not None:
                for patch in patches:
                    path = yaml_edit.normalize_path(patch.get("path"))
                    if config_files.path_is_secret(path):
                        raise ValueError(
                            "credential fields are edited through the secret "
                            f"controls (keep/replace/clear) — refusing to patch {path}"
                        )
                new_raw = yaml_edit.apply_patches(base_raw, patches)
                mode = "patches"
            else:
                new_raw = base_raw
                mode = "patches"

            # Tri-state credential ops (keep / replace / clear) — the only
            # way to touch secret leaves; replacement values are write-only.
            if secret_ops:
                if not spec.has_secrets:
                    raise ValueError(
                        f"{view.filename} has no credential fields — "
                        "use 'patches' instead of 'secrets'"
                    )
                doc = yaml_edit.parse(new_raw)
                for op in secret_ops:
                    action = str(op.get("action", "keep")).lower()
                    path = yaml_edit.normalize_path(op.get("path"))
                    if action == "keep":
                        continue
                    if action not in ("replace", "clear"):
                        raise ValueError(f"invalid secret action {action!r}")
                    if not config_files.path_is_secret(path):
                        raise ValueError(
                            f"{path} is not a credential field — edit it with 'patches'"
                        )
                    if action == "replace":
                        if "value" not in op or op["value"] in (None, ""):
                            raise ValueError(f"secret replace on {path} needs a value")
                        yaml_edit.set_path(doc, path, op["value"])
                    else:  # clear
                        yaml_edit.del_path(doc, path)
                new_raw = yaml_edit.dump(doc, style_raw=new_raw)
                if patches is not None:
                    mode = "patches"
            elif raw is not None:
                new_raw = raw
                mode = "raw"
            if spec.kind == "yaml":
                try:
                    yaml_edit.parse(new_raw)  # syntax guard
                except Exception as exc:  # noqa: BLE001 — ruamel raises YAMLError
                    raise ValueError(f"invalid YAML: {exc}") from exc

            import difflib
            import time as _time

            diff = list(
                difflib.unified_diff(
                    current_raw.splitlines(),
                    new_raw.splitlines(),
                    fromfile=f"a/{view.filename}",
                    tofile=f"b/{view.filename}",
                    lineterm="",
                )
            )
            diff = config_files.mask_diff_lines(diff)  # never leak secrets
            drafts_store.put(
                project_name,
                actor,
                drafts_store.Draft(
                    file_id=file_id,
                    filename=view.filename,
                    content=new_raw,
                    base_sha=expected_sha,
                    mode=mode,
                    updated_at=_time.time(),
                ),
            )
            return {
                "file_id": file_id,
                "filename": view.filename,
                "base_sha": current_sha,
                "mode": mode,
                "diff": diff,
                "changed": bool(diff),
            }

        result = await self._run(_stage)
        # Durability: mirror the staged draft into the DB so it survives
        # a pod restart (Phase 2).
        draft = drafts_store.get(project_name, actor, file_id)
        if draft is not None:
            await drafts_store.persist_put(project_name, actor, draft)
        return result

    async def list_drafts(self, project_name: str, actor: str) -> list[dict[str, Any]]:
        import difflib

        await drafts_store.ensure_loaded(project_name, actor)
        out = []
        p = self._project_dir(project_name)
        for draft in drafts_store.all_for(project_name, actor):
            path = config_files.resolve(p, draft.file_id)
            current = path.read_text(encoding="utf-8") if path else ""
            out.append(
                {
                    **draft.to_dict(),
                    "diff": config_files.mask_diff_lines(
                        list(
                            difflib.unified_diff(
                                current.splitlines(),
                                draft.content.splitlines(),
                                fromfile=f"a/{draft.filename}",
                                tofile=f"b/{draft.filename}",
                                lineterm="",
                            )
                        )
                    ),
                    "stale": bool(path) and config_files.content_sha(current) != draft.base_sha,
                }
            )
        return out

    async def discard_draft(self, project_name: str, actor: str, file_id: str) -> bool:
        await drafts_store.ensure_loaded(project_name, actor)
        removed = drafts_store.remove(project_name, actor, file_id)
        if removed:
            await drafts_store.persist_remove(project_name, actor, file_id)
        return removed

    async def validate_draft(
        self, project_name: str, actor: str, file_id: str
    ) -> dict[str, Any]:
        from app.services.dbt_mgmt import validation

        await drafts_store.ensure_loaded(project_name, actor)
        p = self._project_dir(project_name)
        draft = drafts_store.get(project_name, actor, file_id)
        if draft is None:
            view = config_files.read_file(p, file_id)
            if not view.present:
                raise FileNotFoundError(file_id)
            content = (config_files.resolve(p, file_id)).read_text(encoding="utf-8")
            filename = view.filename
            kind = view.kind
        else:
            content = draft.content
            filename = draft.filename
            kind = config_files.spec(file_id).kind
        return await self._run(
            lambda: validation.validate_content(
                content=content, filename=filename, kind=kind, project_dir=p
            )
        )

    # ------------------------------------------------------------------
    # Phase 2 — cached validation summary (badges on list + detail)
    # ------------------------------------------------------------------

    _VAL_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
    _VAL_TTL = 60.0

    async def validation_summary(self, project_name: str) -> dict[str, Any]:
        """Per-file yamllint summary for the UI badges (TTL-cached)."""
        import time as _time

        from app.services.dbt_mgmt import validation

        now = _time.time()
        hit = self._VAL_CACHE.get(project_name)
        if hit is not None and now - hit[0] < self._VAL_TTL:
            return hit[1]
        p = self._project_dir(project_name)
        if not p.exists():
            raise FileNotFoundError(project_name)

        def _build() -> dict[str, Any]:
            files: dict[str, Any] = {}
            total_errors = total_warnings = 0
            for s in config_files.SPECS:
                path = config_files.resolve(p, s.file_id)
                if path is None:
                    files[s.file_id] = {
                        "present": False,
                        "status": "missing",
                        "errors": 0,
                        "warnings": 0,
                    }
                    continue
                result = validation.validate_content(
                    content=path.read_text(encoding="utf-8"),
                    filename=path.name,
                    kind=s.kind,
                    project_dir=p,
                )
                errors, warnings = result["error_count"], result["warning_count"]
                total_errors += errors
                total_warnings += warnings
                files[s.file_id] = {
                    "present": True,
                    "status": (
                        "error" if errors else ("warnings" if warnings else "clean")
                    ),
                    "errors": errors,
                    "warnings": warnings,
                    "findings": result["findings"][:20],
                }
            status = (
                "error"
                if total_errors
                else ("warnings" if total_warnings else "clean")
            )
            return {
                "project_name": project_name,
                "status": status,
                "errors": total_errors,
                "warnings": total_warnings,
                "files": files,
            }

        out = await self._run(_build)
        self._VAL_CACHE[project_name] = (now, out)
        return out

    def invalidate_validation_cache(self, project_name: str | None = None) -> None:
        if project_name is None:
            self._VAL_CACHE.clear()
        else:
            self._VAL_CACHE.pop(project_name, None)

    async def publish(
        self,
        project_name: str,
        actor: str,
        *,
        branch: str | None = None,
        message: str | None = None,
        create_pr: bool = True,
    ) -> dict[str, Any]:
        """Commit ALL staged drafts on one branch and open the PR."""
        await drafts_store.ensure_loaded(project_name, actor)
        staged = drafts_store.all_for(project_name, actor)
        if not staged:
            raise ValueError("no staged changes to publish")
        self._assert_safe_name(project_name)
        branch = branch or f"cfg/{project_name}_{int(time.time())}"
        self._assert_safe_branch(branch)
        message = message or f"config: update {project_name} project parameters"

        workdir = self.base_path / "_scratch" / project_name
        repo = await self._open_repo_for_write(workdir)
        warnings: list[str] = []
        if repo is None:
            return {
                "published": False,
                "branch": branch,
                "branch_url": None,
                "pr": None,
                "warnings": ["git remote unreachable — nothing was pushed"],
            }

        def _do() -> dict[str, Any]:
            base_branch = self._default_branch(repo)
            if branch == base_branch:
                raise DraftConflict("publishing to the default branch is not allowed; use a review branch")
            repo.git.checkout("-B", branch, f"origin/{base_branch}")
            conflicts = []
            for draft in staged:
                target = workdir / project_name / draft.filename
                if target.exists():
                    current_sha = config_files.content_sha(target.read_text(encoding="utf-8"))
                    if current_sha != draft.base_sha:
                        conflicts.append(draft.filename)
            if conflicts:
                raise DraftConflict(
                    "stale drafts (repo moved on): " + ", ".join(sorted(conflicts))
                )
            for draft in staged:
                target = workdir / project_name / draft.filename
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(draft.content, encoding="utf-8")
            paths = [f"{project_name}/{d.filename}" for d in staged]
            repo.git.add(*paths)
            with repo.config_writer(config_level="repository") as cw:
                cw.set_value("user", "name", "DBT_Manage_Agent")
                cw.set_value("user", "email", "admin@fast2.dev")
            repo.git.commit("-m", message)
            repo.git.push("origin", branch, set_upstream=True)
            return {"base_branch": base_branch, "sha": repo.head.commit.hexsha}

        try:
            result = await self._run(_do)
        except DraftConflict:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("publish failed for %s", project_name)
            raise ValueError(f"publish failed: {exc}") from exc

        pr_payload = None
        if create_pr:
            changed = [f"{project_name}/{d.filename}" for d in staged]
            built = await pr_body.build(
                pr_body.PrContext(
                    kind="config_change",
                    project=project_name,
                    summary=(
                        f"Automated dbt project config change for `{project_name}`: "
                        + ", ".join(f"`{d.filename}`" for d in staged)
                        + ".\n\nMerging this PR triggers the Argo dbt pipeline and the "
                        "control-plane CI sync (f2dc / f2dq regeneration)."
                    ),
                    files=changed,
                    actor=actor or "Data Project Management",
                    branch=branch,
                    title=message,
                ),
                workdir,
            )
            if built.warning:
                warnings.append(built.warning)
            pr_payload = await self._run(
                lambda: create_pull_request(
                    self.repo_url,
                    self.repo_token,
                    base=result["base_branch"],
                    head=branch,
                    title=message,
                    body=built.body,
                )
            )
            if not pr_payload.get("created"):
                warnings.append(f"PR not created: {pr_payload.get('error')}")

        drafts_store.clear(project_name, actor)
        await drafts_store.persist_clear(project_name, actor)
        # Best-effort: refresh the read clone so GETs show the new state.
        try:
            if self.repo is not None:
                await self._run(self.repo.remotes.origin.pull)
        except Exception:  # noqa: BLE001
            pass

        return {
            "published": True,
            "project_name": project_name,
            "branch": branch,
            "branch_url": self._branch_url(branch),
            "sha": result.get("sha"),
            "pr": pr_payload,
            "files": [d.filename for d in staged],
            "warnings": warnings,
            "note": "Merging the PR triggers CI → f2dc/f2dq regeneration.",
        }

    # ------------------------------------------------------------------
    # writes (legacy single-file endpoints, defect-fixed)
    # ------------------------------------------------------------------

    def _render_variables_change(self, project_name: str, variables: dict[str, Any]) -> dict[str, str]:
        p = self._project_dir(project_name)
        path = config_files.resolve(p, AIRFLOW_VARS_ALIAS_FILE)
        filename = path.name if path else f"{config_files.spec(AIRFLOW_VARS_ALIAS_FILE).filename}"
        current = path.read_text(encoding="utf-8") if path else ""
        doc = yaml_edit.parse(current) if current else yaml_edit.parse("")
        if not isinstance(doc, dict):
            doc = yaml_edit.parse("")
        for key in list(doc.keys()):
            if key not in variables:
                del doc[key]
        for key, value in variables.items():
            yaml_edit.set_path(doc, [key], value)
        return {filename: yaml_edit.dump(doc, style_raw=current)}

    def _render_profiles_change(self, project_name: str, profiles: dict[str, Any]) -> dict[str, str]:
        p = self._project_dir(project_name)
        path = config_files.resolve(p, "profiles")
        filename = path.name if path else "profiles.yml"
        current = path.read_text(encoding="utf-8") if path else ""
        current_doc = yaml_edit.parse(current) if current else {}
        # v1 policy: credential values are read-only everywhere.
        for secret_path in config_files.secret_paths(current_doc):
            old = yaml_edit.get_path(current_doc, secret_path)
            new = yaml_edit.get_path(profiles, secret_path, old)
            if new != old:
                raise ValueError(
                    "credential fields are read-only — refusing to write "
                    f"{'.'.join(str(s) for s in secret_path)}"
                )
        doc = yaml_edit.parse(current) if current else yaml_edit.parse("")
        if not isinstance(doc, dict):
            doc = yaml_edit.parse("")
        for key in list(doc.keys()):
            if key not in profiles:
                del doc[key]
        for key, value in profiles.items():
            yaml_edit.set_path(doc, [key], value)
        return {filename: yaml_edit.dump(doc, style_raw=current)}

    def _render_owner_change(self, project_name: str, owner: str) -> dict[str, str]:
        """Owner lives at ``models.<project>.+meta.owner`` + ``DAG_OWNER``."""
        out: dict[str, str] = {}
        p = self._project_dir(project_name)
        dbt_project = p / "dbt_project.yml"
        if dbt_project.is_file():
            current = dbt_project.read_text(encoding="utf-8")
            doc = yaml_edit.parse(current)
            if isinstance(doc, dict):
                models = doc.get("models")
                if not isinstance(models, dict) or not models:
                    yaml_edit.set_path(doc, ["models", project_name, "+meta", "owner"], owner)
                else:
                    key = project_name if project_name in models else next(iter(models))
                    yaml_edit.set_path(doc, ["models", key, "+meta", "owner"], owner)
                out["dbt_project.yml"] = yaml_edit.dump(doc, style_raw=current)

        vars_path = config_files.resolve(p, AIRFLOW_VARS_ALIAS_FILE)
        if vars_path is not None:
            current = vars_path.read_text(encoding="utf-8")
            doc = yaml_edit.parse(current)
            if isinstance(doc, dict) and doc:
                root_key = next(iter(doc))
                inner = doc[root_key]
                if isinstance(inner, dict):
                    yaml_edit.set_path(doc, [root_key, "DAG_OWNER"], owner)
                    out[vars_path.name] = yaml_edit.dump(doc, style_raw=current)
        return out

    async def update_variables(self, project_name: str, variables: dict[str, Any]) -> Path:
        files = self._render_variables_change(project_name, variables)
        result = await self._commit_files(
            project_name,
            files,
            branch=f"upd/{project_name}-{int(time.time())}",
            message=f"chore: update parameters of {project_name}",
        )
        if result.get("warnings"):
            logger.warning("update_variables warnings: %s", result["warnings"])
        filename = next(iter(files))
        return self._project_dir(project_name) / filename

    async def update_profiles(self, project_name: str, profiles: dict[str, Any]) -> Path:
        files = self._render_profiles_change(project_name, profiles)
        result = await self._commit_files(
            project_name,
            files,
            branch=f"upd/{project_name}-{int(time.time())}",
            message=f"chore: update profiles of {project_name}",
        )
        if result.get("warnings"):
            logger.warning("update_profiles warnings: %s", result["warnings"])
        filename = next(iter(files))
        return self._project_dir(project_name) / filename

    async def update_owner(self, project_name: str, owner: str) -> Path:
        files = self._render_owner_change(project_name, owner)
        if not files:
            raise FileNotFoundError(project_name)
        result = await self._commit_files(
            project_name,
            files,
            branch=f"upd/{project_name}-owner-{int(time.time())}",
            message=f"chore: set owner of {project_name} to {owner}",
        )
        if result.get("warnings"):
            logger.warning("update_owner warnings: %s", result["warnings"])
        filename = next(iter(files))
        return self._project_dir(project_name) / filename

    async def update_project(
        self, project_id: str, fields: dict[str, Any]
    ) -> dict[str, Any]:
        """Partial update (``owner`` / ``variables`` / ``profiles``) — one commit."""
        if not isinstance(fields, dict) or not fields:
            raise ValueError("fields must be a non-empty dict")
        target = self._project_dir(project_id)
        if not target.exists():
            raise FileNotFoundError(project_id)

        allowed = {"owner", "variables", "profiles"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"unknown fields: {sorted(bad)}")

        files: dict[str, str] = {}
        changed: list[str] = []
        if "owner" in fields:
            files.update(self._render_owner_change(project_id, str(fields["owner"])))
            changed.append("owner")
        if "variables" in fields:
            files.update(self._render_variables_change(project_id, dict(fields["variables"])))
            changed.append("variables")
        if "profiles" in fields:
            files.update(self._render_profiles_change(project_id, dict(fields["profiles"])))
            changed.append("profiles")

        result = await self._commit_files(
            project_id,
            files,
            branch=f"upd/{project_id}-{int(time.time())}",
            message=f"chore: update {','.join(changed)}",
        )
        return {
            "status": "updated",
            "project_name": project_id,
            "changed_keys": changed,
            "branch_name": result["branch"],
            "branch_url": result["branch_url"],
            "warnings": result["warnings"],
        }

    # ------------------------------------------------------------------
    # rename (product decision: copy + 3-part rewrite, own function)
    # ------------------------------------------------------------------

    async def rename(
        self,
        project_name: str,
        new_name: str,
        *,
        keep_original: bool = False,
        create_pr: bool = True,
    ) -> dict[str, Any]:
        self._assert_safe_name(project_name)
        self._assert_safe_name(new_name)
        if not self._project_dir(project_name).exists():
            raise FileNotFoundError(project_name)

        branch = f"cfg/rename_{new_name}_{int(time.time())}"
        workdir = self.base_path / "_scratch" / project_name
        repo = await self._open_repo_for_write(workdir)
        if repo is None:
            raise ValueError("git remote unreachable — rename not pushed")

        def _do() -> dict[str, Any]:
            base_branch = self._default_branch(repo)
            if branch == base_branch:
                raise DraftConflict("publishing to the default branch is not allowed; use a review branch")
            repo.git.checkout("-B", branch, f"origin/{base_branch}")
            result = rename_project_tree(
                workdir, project_name, new_name, keep_original=keep_original
            )
            repo.git.add(A=True)
            with repo.config_writer(config_level="repository") as cw:
                cw.set_value("user", "name", "DBT_Manage_Agent")
                cw.set_value("user", "email", "admin@fast2.dev")
            repo.git.commit(
                "-m",
                f"rename: {project_name} -> {new_name}"
                + ("" if keep_original else " (move)"),
            )
            repo.git.push("origin", branch, set_upstream=True)
            return {"base_branch": base_branch, **result}

        try:
            result = await self._run(_do)
        except RenameError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("rename failed for %s", project_name)
            raise ValueError(f"rename failed: {exc}") from exc

        pr_payload = None
        warnings = list(result.get("warnings") or [])
        if create_pr:
            move_note = (
                "The original project is **kept as a copy**."
                if keep_original
                else "The original project directory is removed (move)."
            )
            built = await pr_body.build(
                pr_body.PrContext(
                    kind="rename",
                    project=new_name,
                    summary=(
                        f"Project rename `{project_name}` -> `{new_name}` from Data Project Management. "
                        "Rewrites: folder name, `dbt_project.yml` `name:`, `profiles.yml` profile name. "
                        + move_note
                    ),
                    files=[f"{project_name}/", f"{new_name}/"],
                    branch=branch,
                    title=f"rename: {project_name} -> {new_name}",
                ),
                workdir,
            )
            if built.warning:
                warnings.append(built.warning)
            pr_payload = await self._run(
                lambda: create_pull_request(
                    self.repo_url,
                    self.repo_token,
                    base=result["base_branch"],
                    head=branch,
                    title=f"rename: {project_name} -> {new_name}",
                    body=built.body,
                )
            )
            if not pr_payload.get("created"):
                warnings.append(f"PR not created: {pr_payload.get('error')}")

        return {
            "status": "renamed",
            "project_name": project_name,
            "new_name": new_name,
            "new_path": str(self.base_path / "dbt_projects" / new_name),
            "keep_original": keep_original,
            "changed_files": result.get("changed_files"),
            "branch_name": branch,
            "branch_url": self._branch_url(branch),
            "pr": pr_payload,
            "warnings": warnings,
            "note": "The rename lands when the PR merges; CI then re-materialises the project.",
        }

    # ------------------------------------------------------------------
    # create / refresh / archive / delete
    # ------------------------------------------------------------------

    async def create_project(
        self,
        name: str,
        level: str = "DEV",
        owner_email: str = "",
        features: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Scaffold a new dbt project and push it to the repo (branch)."""
        features = dict(features or {})
        self._assert_safe_name(name)

        target = self._project_dir(name)
        if target.exists():
            raise FileExistsError(f"project {name} already exists at {target}")

        warnings: list[str] = []

        # 1. Render the dbt scaffold.
        try:
            from app.services.dbt_init.renderer import render_templates

            rendered = render_templates(
                "k8s",
                {
                    "operator": "k8s",
                    "dbt_project_name": name,
                    "dbt_project_owner": owner_email or "unknown",
                    "init_version": "2",
                    "project_level": level,
                    **features,
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("renderer failed, falling back to minimal scaffold: %s", exc)
            rendered = {
                f"{name}/dbt_project.yml": (
                    f"name: {name}\nversion: '1.0.0'\nprofile: default\n"
                    f"config-version: 2\nvars:\n  owner: {owner_email or 'unknown'}\n"
                    f"  level: {level}\n"
                ),
                f"{name}/variables.yml": "version: 2\n",
                f"{name}/profiles.yml": f"{name}:\n  target: dev\n  outputs:\n    dev:\n      type: bigquery\n",
                f"{name}/.gitkeep": "",
            }

        # 2. Strip the "<name>/" prefix — files are committed inside the
        #    project directory of ONE clone (write + commit together).
        files = {
            key.split("/", 1)[1]: body
            for key, body in rendered.items()
            if "/" in key and key.startswith(f"{name}/")
        }

        branch = f"feat/{name}-{int(time.time())}"
        result = await self._commit_files(
            name,
            files,
            branch=branch,
            message=f"feat: scaffold {name}",
            pr_summary=f"Scaffolding for the new dbt project `{name}`.",
            pr_kind="new_project",
        )
        warnings.extend(result.get("warnings") or [])
        if not result.get("pushed"):
            warnings.append(
                "remote unreachable — project scaffold created on disk only; "
                "run 'refresh' when the repo is back."
            )
            # Local fallback: write into the read clone so the UI sees it.
            project_dir = self._project_dir(name)
            project_dir.mkdir(parents=True, exist_ok=True)
            for rel_name, body in files.items():
                out = project_dir / rel_name
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(body, encoding="utf-8")

        return {
            "status": "created",
            "project_name": name,
            "path": str(target),
            "branch_name": branch,
            "branch_url": result["branch_url"],
            "pr": result.get("pr"),
            "warnings": warnings,
        }

    async def refresh(self, project_name: str) -> dict[str, Any]:
        def _pull() -> str:
            if self.repo is None:
                return "no repo"
            self.repo.remotes.origin.pull()
            return self.repo.head.commit.hexsha

        sha = await self._run(_pull)
        return {"status": "refreshed", "commit_sha": sha}

    async def repository_refresh(self) -> dict[str, Any]:
        return await self.refresh("<repo>")

    async def archive(self, project_name: str) -> dict[str, Any]:
        p = self._project_dir(project_name)
        if not p.exists():
            raise FileNotFoundError(project_name)
        tarball = f"/tmp/{project_name}.tar.gz"

        def _tar() -> None:
            import tarfile

            with tarfile.open(tarball, "w:gz") as tar:
                tar.add(str(p), arcname=project_name)

        await self._run(_tar)

        def _upload() -> None:
            self.minio.fput_object(
                settings.minio_bucket_name,
                f"archives/{project_name}.tar.gz",
                tarball,
            )

        await self._run(_upload)
        return {"status": "archived", "path": tarball}

    async def delete(self, project_name: str) -> dict[str, Any]:
        p = self._project_dir(project_name)
        if not p.exists():
            raise FileNotFoundError(project_name)
        await self._run(shutil.rmtree, str(p))
        return {"status": "deleted", "project_name": project_name}

    async def delete_clean(self, project_name: str) -> dict[str, Any]:
        await self.delete(project_name)
        logger.info("warehouse cleanup requested for %s (deferred to dbt run)", project_name)
        return {"status": "cleaned", "project_name": project_name}

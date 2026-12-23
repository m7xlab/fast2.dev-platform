"""Git helpers for dbt project init (Stage 5 + Phase 1).

Originally ported from the GitLab push logic of the removed legacy dbt-init API.
"""
from __future__ import annotations

import asyncio
import logging
import random
import shutil
import string
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from git import Repo

from app.config import settings

logger = logging.getLogger("control_plane.dbt_init.git")


def _hostname(repo_url: str) -> str:
    return (urlsplit(repo_url).hostname or "").lower()


def _is_gitlab_host(repo_url: str) -> bool:
    host = _hostname(repo_url)
    if "gitlab" in host:
        return True
    if "github" in host:
        return False
    provider = (settings.git_provider or "").lower()
    return provider == "gitlab"


def build_authed_url(repo_url: str, token: str | None = None) -> str:
    """Embed a PAT in an HTTPS git URL.

    GitLab uses ``oauth2:TOKEN@``. GitHub (and other HTTPS hosts) use
    ``x-access-token:TOKEN@``. Host is detected from the URL; ``GIT_PROVIDER``
    overrides when set.
    """
    if token is None:
        token = settings.group_access_token.get_secret_value()
    if not token or not repo_url.startswith("https://"):
        return repo_url
    parsed = urlsplit(repo_url)
    if parsed.username:
        return repo_url
    userinfo = f"oauth2:{token}" if _is_gitlab_host(repo_url) else f"x-access-token:{token}"
    netloc = f"{userinfo}@{parsed.netloc}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def branch_url(repo_url: str, branch: str) -> str:
    """Web UI URL for a branch (no credentials). GitLab uses ``/-/tree/``."""
    parsed = urlsplit(repo_url)
    if parsed.username:
        netloc = parsed.hostname or ""
        if parsed.port:
            netloc = f"{netloc}:{parsed.port}"
        repo_url = urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))
    base = repo_url[:-4] if repo_url.endswith(".git") else repo_url
    if _is_gitlab_host(repo_url):
        return f"{base}/-/tree/{branch}"
    return f"{base}/tree/{branch}"


def _owner_and_name(repo_url: str) -> tuple[str, str] | None:
    parts = [p for p in urlsplit(repo_url).path.strip("/").split("/") if p]
    if len(parts) < 2:
        return None
    return parts[-2], parts[-1].removesuffix(".git")


def _provider(repo_url: str) -> str:
    """``github`` | ``gitlab`` | ``gitea`` — from the host / GIT_PROVIDER."""
    host = _hostname(repo_url)
    override = (settings.git_provider or "").lower()
    if override in {"github", "gitlab", "gitea"}:
        return override
    if "gitlab" in host:
        return "gitlab"
    if "gitea" in host:
        return "gitea"
    return "github"


def create_pull_request(
    repo_url: str,
    token: str | None = None,
    *,
    base: str,
    head: str,
    title: str,
    body: str = "",
) -> dict[str, Any]:
    """Open a PR / merge request via the repo provider's REST API.

    The API endpoint is derived from ``repo_url`` (no hardcoded hosts):
    ``github.com`` → api.github.com, other GitHub-style hosts →
    ``/api/v3``, GitLab hosts → ``/api/v4``, Gitea hosts → ``/api/v1``.
    ``GIT_PROVIDER`` overrides detection.

    Never raises — returns ``{"created": bool, "url": ..., "number": ...,
    "provider": ..., "error": ...}`` so callers can surface a warning
    instead of failing the publish.
    """
    import requests

    if token is None:
        token = settings.group_access_token.get_secret_value()
    ident = _owner_and_name(repo_url)
    if not ident or not token:
        return {
            "created": False,
            "url": None,
            "number": None,
            "provider": _provider(repo_url),
            "error": "cannot derive owner/repo or no token configured",
        }
    owner, name = ident
    provider = _provider(repo_url)
    host = _hostname(repo_url)
    scheme = urlsplit(repo_url).scheme or "https"
    if provider == "github":
        api = (
            "https://api.github.com"
            if host in {"github.com", "www.github.com"}
            else f"{scheme}://{host}/api/v3"
        )
        url = f"{api}/repos/{owner}/{name}/pulls"
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
        payload = {"title": title, "head": head, "base": base, "body": body}
    elif provider == "gitlab":
        from urllib.parse import quote

        url = f"{scheme}://{host}/api/v4/projects/{quote(f'{owner}/{name}', safe='')}/merge_requests"
        headers = {"PRIVATE-TOKEN": token}
        payload = {
            "title": title,
            "source_branch": head,
            "target_branch": base,
            "description": body,
        }
    else:  # gitea
        url = f"{scheme}://{host}/api/v1/repos/{owner}/{name}/pulls"
        headers = {"Authorization": f"token {token}"}
        payload = {"title": title, "head": head, "base": base, "body": body}

    try:
        resp = requests.post(url, json=payload, headers=headers, timeout=30)
    except Exception as exc:  # noqa: BLE001 — warnings pattern
        return {
            "created": False,
            "url": None,
            "number": None,
            "provider": provider,
            "error": f"PR API unreachable: {exc}",
        }
    if resp.status_code >= 300:
        return {
            "created": False,
            "url": None,
            "number": None,
            "provider": provider,
            "error": f"PR API returned {resp.status_code}: {resp.text[:200]}",
        }
    data = resp.json() if resp.content else {}
    if provider == "gitlab":
        return {
            "created": True,
            "url": data.get("web_url"),
            "number": data.get("iid"),
            "provider": provider,
            "error": None,
        }
    return {
        "created": True,
        "url": data.get("html_url"),
        "number": data.get("number"),
        "provider": provider,
        "error": None,
    }


def _build_authed_url(repo_url: str) -> str:
    return build_authed_url(repo_url)


def _branch_url(repo_url: str, branch: str) -> str:
    return branch_url(repo_url, branch)


def merge_directories(source_path: Path, destination_path: Path, *, overwrite: bool = True) -> None:
    if not source_path.is_dir():
        return
    destination_path.mkdir(parents=True, exist_ok=True)
    for item in source_path.iterdir():
        src = item
        dst = destination_path / item.name
        if src.is_dir():
            merge_directories(src, dst, overwrite=overwrite)
        elif overwrite or not dst.exists():
            if src.name == ".gitkeep" and any(destination_path.iterdir()):
                continue
            shutil.copy2(src, dst)


async def clone_or_pull(target_dir: Path, branch: str) -> Repo:
    repo_url = _build_authed_url(str(settings.data_model_repo_url))

    def _clone() -> Repo:
        if (target_dir / ".git").exists():
            repo = Repo(str(target_dir))
            repo.git.fetch()
            try:
                repo.git.checkout(branch)
                repo.git.pull("origin", branch)
            except Exception:  # noqa: BLE001
                repo.git.checkout("-B", branch)
            return repo
        try:
            return Repo.clone_from(repo_url, str(target_dir), branch=branch)
        except Exception:  # noqa: BLE001
            repo = Repo.clone_from(repo_url, str(target_dir))
            repo.git.checkout("-B", branch)
            return repo

    return await asyncio.to_thread(_clone)


async def checkout_branch(target_dir: Path, branch: str) -> None:
    def _do() -> None:
        repo = Repo(str(target_dir))
        repo.git.checkout("-B", branch)

    await asyncio.to_thread(_do)


async def push(target_dir: Path, branch: str, commit_msg: str) -> None:
    def _do() -> None:
        repo = Repo(str(target_dir))
        with repo.config_writer(config_level="repository") as cw:
            cw.set_value("user", "name", "DBT_Init_Agent")
            cw.set_value("user", "email", "admin@fast2.dev")
        repo.git.add("--all")
        if not repo.is_dirty() and not repo.untracked_files:
            raise RuntimeError("Nothing to commit")
        repo.git.commit("-m", commit_msg)
        repo.git.push("origin", branch, set_upstream=True)

    await asyncio.to_thread(_do)


async def publish_project(
    *,
    project_dir: Path,
    project_name: str,
    branch_name: str,
    reinit: bool = False,
    commit_msg: str | None = None,
) -> dict[str, Any]:
    """Clone data-model repo, copy/merge project, branch, commit, push."""
    repo_url = str(settings.data_model_repo_url)
    authed = _build_authed_url(repo_url)
    clone_dir = Path(
        "/tmp/cpl_clone_"
        + "".join(random.choices(string.ascii_uppercase + string.digits, k=8))
    )
    msg = commit_msg or f"New {project_name} DBT Project Upload"

    def _do() -> dict[str, Any]:
        if clone_dir.exists():
            shutil.rmtree(clone_dir)
        repo = Repo.clone_from(authed, str(clone_dir))
        with repo.config_writer(config_level="repository") as cw:
            cw.set_value("user", "name", "DBT_Init_Agent")
            cw.set_value("user", "email", "admin@fast2.dev")

        dest = clone_dir / project_name
        example = project_dir / "models" / "example"
        if example.is_dir():
            shutil.rmtree(example, ignore_errors=True)

        refresh = None
        if reinit:
            from app.services.dbt_init.reinit_filter import prune_generated

            refresh = prune_generated(project_dir, dest)
            if not refresh.has_changes:
                shutil.rmtree(clone_dir, ignore_errors=True)
                return {
                    "success": True,
                    "up_to_date": True,
                    "branch_name": None,
                    "branch_url": None,
                    "refresh": vars(refresh),
                }
            merge_directories(project_dir / "models", dest / "models", overwrite=False)
            merge_directories(project_dir / "macros", dest / "macros", overwrite=False)
        else:
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(project_dir, dest)

        branch = branch_name or (
            "DD_" + "".join(random.choices(string.ascii_uppercase + string.digits, k=8))
        )
        try:
            default_branch = repo.active_branch.name
        except TypeError:
            default_branch = "main"
        if branch in ("main", "master", default_branch):
            shutil.rmtree(clone_dir, ignore_errors=True)
            return {"success": False, "error_message": "pushing to the default branch is not allowed; use a review branch"}
        repo.git.checkout("-B", branch)
        repo.git.add("--all")
        if not repo.is_dirty() and not repo.untracked_files:
            shutil.rmtree(clone_dir, ignore_errors=True)
            return {"success": False, "error_message": "Nothing to commit"}

        repo.git.commit("-m", msg)
        repo.git.push(authed, branch)
        shutil.rmtree(clone_dir, ignore_errors=True)
        return {
            "success": True,
            "branch_name": branch,
            "branch_url": _branch_url(repo_url, branch),
            "refresh": vars(refresh) if refresh is not None else None,
        }

    return await asyncio.to_thread(_do)

"""Git operations: authenticated checkout, change detection and DAG repo publishing.

Credentials never end up in a remote URL or ``.git/config`` (the checked-out
tree is shipped between steps as an artifact), they are served through
``GIT_ASKPASS`` from the ``fast2dev-argo-workflows-secrets`` environment.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from .util import CIError, bullet, info, ok, run, section, skip, warn

CHANGES_FILE = ".f2d/changes.json"
NULL_SHA = "0" * 40
IGNORED_PARTS = {"dbt_packages", "target", "logs"}


def _git_username() -> str:
    provider = os.environ.get("GIT_PROVIDER", "").lower()
    if provider == "github":
        return "x-access-token"
    return os.environ.get("PRIVATE_ACCESS_NAME") or "oauth2"


def _askpass_env(token: str | None = None) -> dict[str, str]:
    token = token if token is not None else os.environ.get("PRIVATE_ACCESS_TOKEN")
    if not token:
        return {}
    script = Path(tempfile.gettempdir()) / "f2d-askpass.sh"
    script.write_text('#!/bin/sh\ncase "$1" in Username*) echo "$F2D_GIT_USER";; *) echo "$PRIVATE_ACCESS_TOKEN";; esac\n')
    script.chmod(stat.S_IRWXU)
    return {
        "GIT_ASKPASS": str(script),
        "GIT_TERMINAL_PROMPT": "0",
        "F2D_GIT_USER": _git_username(),
        "PRIVATE_ACCESS_TOKEN": token,
    }


def _with_user(repo_url: str) -> str:
    parsed = urlparse(repo_url)
    if parsed.scheme not in ("http", "https") or "@" in parsed.netloc:
        return repo_url
    return parsed._replace(netloc=f"{_git_username()}@{parsed.netloc}").geturl()


def git(*args: str, cwd: Path | str, capture: bool = False, check: bool = True):
    return run(["git", *args], cwd=cwd, env=_askpass_env(), capture=capture, check=check)


def checkout(repo_url: str, revision: str, dest: Path, base_ref: str = "", before_sha: str = "") -> None:
    """Full clone at ``revision``: later steps get it as an artifact and have no git credentials."""
    section("Checkout")
    info(f"repository  {repo_url}")
    info(f"revision    {revision}")
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    env = _askpass_env()
    for attempt in range(1, 4):
        try:
            run(
                ["git", "clone", "--no-checkout", _with_user(repo_url), str(dest)],
                env=env,
                quiet=True,
                label="clone repository",
            )
            break
        except CIError:
            if attempt == 3:
                raise
            warn(f"clone failed, retrying ({attempt}/3)")
            shutil.rmtree(dest, ignore_errors=True)
            time.sleep(5 * attempt)
    git("config", "advice.detachedHead", "false", cwd=dest)
    run(["git", "fetch", "origin", revision], cwd=dest, env=_askpass_env(), check=False, quiet=True, label=f"fetch {revision[:12]}")
    run(["git", "checkout", "--force", revision], cwd=dest, env=_askpass_env(), quiet=True, label=f"checkout {revision[:12]}")
    if base_ref:
        run(
            ["git", "fetch", "origin", f"+refs/heads/{base_ref}:refs/remotes/origin/{base_ref}"],
            cwd=dest,
            env=_askpass_env(),
            quiet=True,
            label=f"fetch base {base_ref}",
        )
    if before_sha and before_sha != NULL_SHA:
        run(["git", "fetch", "origin", before_sha], cwd=dest, env=_askpass_env(), check=False, quiet=True, label=f"fetch parent {before_sha[:12]}")
    ok(f"working tree at {revision[:12]}")


@dataclass
class Changes:
    mode: str
    revision: str
    base: str
    files: list[str] = field(default_factory=list)
    projects: list[str] = field(default_factory=list)
    branch_files: list[str] = field(default_factory=list)

    def files_for(self, project: str) -> list[str]:
        prefix = project + "/"
        return [f for f in self.files if f.startswith(prefix)]

    def lint_files_for(self, project: str) -> list[str]:
        """Files changed on the whole branch (vs the default branch) when known."""
        prefix = project + "/"
        source = self.branch_files or self.files
        return [f for f in source if f.startswith(prefix)]

    def save(self, repo: Path) -> None:
        path = repo / CHANGES_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2))

    @classmethod
    def load(cls, repo: Path) -> "Changes":
        path = repo / CHANGES_FILE
        if not path.exists():
            raise CIError(f"{CHANGES_FILE} not found; run 'fast2dev-ci detect' first")
        data = json.loads(path.read_text())
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


def is_relevant(path: str) -> bool:
    parts = path.split("/")
    if len(parts) < 2 or parts[0].startswith("."):
        return False
    return not any(p in IGNORED_PARTS for p in parts[1:])


def dbt_projects(repo: Path) -> list[str]:
    return sorted(p.parent.name for p in repo.glob("*/dbt_project.yml") if not p.parent.name.startswith("."))


def _commit_exists(repo: Path, sha: str) -> bool:
    return bool(sha) and sha != NULL_SHA and git("cat-file", "-e", f"{sha}^{{commit}}", cwd=repo, check=False).returncode == 0


def diff_files(repo: Path, mode: str, revision: str, base_ref: str = "", before_sha: str = "") -> tuple[str, list[str]]:
    """Return (base used, changed paths) for the pipeline mode."""
    if mode == "pr" and base_ref:
        base = f"origin/{base_ref}"
        out = git("diff", "--name-only", f"{base}...{revision}", cwd=repo, capture=True).stdout
    elif _commit_exists(repo, before_sha):
        base = before_sha
        out = git("diff", "--name-only", before_sha, revision, cwd=repo, capture=True).stdout
    else:
        base = f"{revision}^"
        out = git("diff-tree", "--no-commit-id", "--name-only", "-r", "--root", revision, cwd=repo, capture=True).stdout
    return base, sorted({line.strip() for line in out.splitlines() if line.strip()})


def default_branch(repo: Path) -> str:
    ref = git("symbolic-ref", "--short", "refs/remotes/origin/HEAD", cwd=repo, capture=True, check=False).stdout.strip()
    if ref.startswith("origin/"):
        return ref[len("origin/"):]
    for name in ("main", "master"):
        if git("rev-parse", "--verify", "--quiet", f"origin/{name}", cwd=repo, check=False).returncode == 0:
            return name
    return "main"


def branch_files(repo: Path, revision: str) -> tuple[str, list[str]]:
    """Files added/changed on this branch vs the default branch (empty on the default branch)."""
    base = default_branch(repo)
    merge_base = git("merge-base", f"origin/{base}", revision, cwd=repo, capture=True, check=False).stdout.strip()
    head = git("rev-parse", revision, cwd=repo, capture=True, check=False).stdout.strip()
    if not merge_base or merge_base == head:
        return base, []
    out = git("diff", "--name-only", "--diff-filter=ACMR", merge_base, revision, cwd=repo, capture=True, check=False).stdout
    return base, sorted({line.strip() for line in out.splitlines() if line.strip()})


def detect(repo: Path, mode: str, revision: str, base_ref: str = "", before_sha: str = "", all_projects: bool = False) -> Changes:
    projects = dbt_projects(repo)
    if all_projects:
        files = [str(p.relative_to(repo)) for name in projects for p in (repo / name).rglob("*") if p.is_file()]
        base = "full"
    else:
        base, files = diff_files(repo, mode, revision, base_ref, before_sha)
    files = [f for f in files if is_relevant(f)]
    changed = sorted({f.split("/", 1)[0] for f in files} & set(projects))
    changes = Changes(mode=mode, revision=revision, base=base, files=files, projects=changed)
    section("Change detection")
    info(f"mode {mode}  ·  compared to {base}")
    if mode == "branch" and not all_projects:
        default, on_branch = branch_files(repo, revision)
        changes.branch_files = [f for f in on_branch if is_relevant(f)]
        if changes.branch_files:
            info(f"lint scope  {len(changes.branch_files)} file(s) changed on this branch vs origin/{default}")
        else:
            info("lint scope  files of this push (default branch or no merge base)")
    if not changed:
        skip("no dbt project files changed — lint/quality will be skipped")
    else:
        ok(f"{len(changed)} dbt project(s) to check")
        for name in changed:
            hits = changes.files_for(name)
            bullet(f"{name}  ({len(hits)} file{'s' if len(hits) != 1 else ''})")
            for path in hits:
                bullet(path)
    return changes


_PLACEHOLDER_USERS = {"x-access-token", "oauth2", "git", "gitlab-ci-token"}


def _dag_clone_args(url: str, base_env: dict[str, str]) -> tuple[str, dict[str, str]]:
    """HTTPS DAG remotes use GIT_ASKPASS; never put a token in the clone URL."""
    parsed = urlparse(url)
    env = dict(base_env)
    if parsed.scheme not in ("http", "https"):
        return url, env
    token = os.environ.get("PRIVATE_ACCESS_TOKEN", "")
    if parsed.password:
        token = token or parsed.password
    elif parsed.username and parsed.username not in _PLACEHOLDER_USERS:
        token = token or parsed.username
    host = parsed.hostname or ""
    if parsed.port:
        host = f"{host}:{parsed.port}"
    clean = parsed._replace(netloc=host).geturl()
    env.update(_askpass_env(token or None))
    return _with_user(clean), env


class DagRepo:
    """Working copy of the Airflow DAG repository (``DAG_REPO_PUSH``, SSH)."""

    def __init__(self, workdir: Path):
        self.url = os.environ.get("DAG_REPO_PUSH", "")
        if not self.url:
            raise CIError("DAG_REPO_PUSH is not set; cannot publish DAGs to the Airflow DAG repository")
        self.path = workdir / "airflow-dags"
        key = self._key_file()
        known_hosts = Path(tempfile.gettempdir()) / "f2d_known_hosts"
        self.env = {
            "GIT_SSH_COMMAND": f"ssh -i {key} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile={known_hosts}",
            "GIT_AUTHOR_NAME": os.environ.get("GIT_USER_NAME") or os.environ.get("CUSTOMER") or "fast2dev-ci",
            "GIT_AUTHOR_EMAIL": os.environ.get("GIT_USER_EMAIL") or "ci@fast2.dev",
        }
        self.env["GIT_COMMITTER_NAME"] = self.env["GIT_AUTHOR_NAME"]
        self.env["GIT_COMMITTER_EMAIL"] = self.env["GIT_AUTHOR_EMAIL"]

    @staticmethod
    def _key_file() -> str:
        """SSH key from ``F2D_SSH_PRIVATE_KEY`` (secretKeyRef) or a mounted file at ``F2D_SSH_KEY``."""
        content = os.environ.get("F2D_SSH_PRIVATE_KEY", "")
        if not content:
            return os.environ.get("F2D_SSH_KEY", "/etc/f2d/ssh/id_rsa")
        path = Path(tempfile.gettempdir()) / "f2d-ssh" / "id_rsa"
        path.parent.mkdir(mode=0o700, exist_ok=True)
        path.write_text(content if content.endswith("\n") else content + "\n")
        path.chmod(0o600)
        return str(path)

    def _git(self, *args: str, check: bool = True, capture: bool = False):
        return run(["git", *args], cwd=self.path, env=self.env, check=check, capture=capture)

    def clone(self) -> "DagRepo":
        if self.path.exists():
            shutil.rmtree(self.path)
        url, env = _dag_clone_args(self.url, self.env)
        self.env = env
        run(["git", "clone", "--depth", "1", url, str(self.path)], env=env, quiet=True, label="clone DAG repository")
        return self

    def write(self, rel: str, source: Path) -> None:
        dest = self.path / rel
        if source.is_dir():
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(source, dest, ignore=shutil.ignore_patterns(".git", "target", "dbt_packages", "logs", ".f2d"))
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)

    def remove(self, rel: str) -> None:
        dest = self.path / rel
        if dest.is_dir():
            shutil.rmtree(dest)
        elif dest.exists():
            dest.unlink()

    def push(self, message: str, attempts: int = 5) -> bool:
        """Commit everything and push, rebasing on concurrent pushes. Returns False if nothing changed."""
        self._git("add", "-A")
        if self._git("diff", "--cached", "--quiet", check=False).returncode == 0:
            info("DAG repository already up to date")
            return False
        self._git("commit", "-m", message)
        for attempt in range(1, attempts + 1):
            if self._git("push", "origin", "HEAD", check=False).returncode == 0:
                return True
            warn(f"DAG repository push rejected, rebasing ({attempt}/{attempts})")
            self._git("pull", "--rebase", "--depth", "50", "origin", check=False)
            time.sleep(2 * attempt)
        raise CIError("could not push to the DAG repository after retries")

"""Generate-only mode: render every deployment file without touching anything remote.

The wizard and the deployers run as usual with ``dry_run=True``. This module adds the
safety net around them: a placeholder kubeconfig that points at no real cluster, and a
guard that skips any command or HTTP call that would reach a cloud, a cluster or a git
remote, even when a deployer forgets its own dry-run check.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from utils.helm_utils import GENERATE_ONLY_ENV

PLATFORM_DIR = Path(__file__).resolve().parents[1]
TEMPLATES_DIR = PLATFORM_DIR / "utils" / "templates" / "dry_run"
PLACEHOLDER_KUBECONFIG = TEMPLATES_DIR / "kubeconfig.yaml"
PLACEHOLDER_SA_JSON = TEMPLATES_DIR / "gcp_sa.json"
DEFAULT_STATE_FILE = "cli/state/generated_state.json"
DEPLOY_STATE_FILE = "cli/state/deployment_state.json"

REMOTE_TOOLS = {
    "kubectl", "helm", "terragrunt", "terraform", "gcloud", "gsutil", "bq",
    "aws", "az", "vault", "curl", "wget", "ssh", "scp", "argo", "docker", "podman",
}
REMOTE_GIT_COMMANDS = {"clone", "push", "pull", "fetch", "ls-remote", "remote", "submodule"}
SKIPPED_DIRS = {".venv", "__pycache__", ".git", "node_modules", ".pytest_cache", ".terragrunt-cache", ".terraform"}


class RemoteCallBlocked(RuntimeError):
    """Raised in strict mode when generate-only code tries to reach a remote system."""


def _argv(command) -> list[str]:
    if isinstance(command, (list, tuple)):
        return [str(part) for part in command]
    try:
        return shlex.split(str(command))
    except ValueError:
        return str(command).split()


VALUE_OPTIONS = {"--kubeconfig", "--context", "-n", "--namespace", "-C", "-c", "-f", "--git-dir", "--work-tree", "-o"}
WRAPPERS = {"env", "sudo", "bash", "sh", "zsh", "exec"}


def _words(argv: list[str]) -> list[str]:
    words, skip = [], False
    for word in argv:
        if skip:
            skip = False
            continue
        if word in VALUE_OPTIONS:
            skip = True
            continue
        if word.startswith("-") or ("=" in word and not word.startswith(("/", "."))):
            continue
        words.append(word)
    return words


def _program(argv: list[str]) -> tuple[str, list[str]]:
    words = _words(argv)
    while words and os.path.basename(words[0]) in WRAPPERS:
        words = words[1:]
    if not words:
        return "", []
    return os.path.basename(words[0]), words[1:]


def _chunks(command) -> list[list[str]]:
    argv = _argv(command)
    if len(argv) >= 3 and os.path.basename(argv[0]) in WRAPPERS and "-c" in argv:
        argv = _argv(argv[argv.index("-c") + 1])
    text = " ".join(shlex.quote(a) if " " in a else a for a in argv)
    for sep in ("&&", "||", "|"):
        text = text.replace(sep, ";")
    return [_argv(chunk) for chunk in text.split(";") if chunk.strip()]


def _remote_chunk(command) -> tuple[str, list[str]] | None:
    for chunk in _chunks(command):
        name, rest = _program(chunk)
        if name in REMOTE_TOOLS:
            return name, rest
        if name == "git" and REMOTE_GIT_COMMANDS.intersection(rest[:1] or rest):
            return name, [w for w in rest if w in REMOTE_GIT_COMMANDS][:1]
    return None


def is_remote(command) -> bool:
    """True when ``command`` would talk to a cloud, a cluster or a git remote."""
    return _remote_chunk(command) is not None


def describe(command) -> str:
    """Tool and subcommand only; arguments may carry secrets."""
    found = _remote_chunk(command)
    if found is None:
        found = _program(_argv(command))
    name, rest = found
    return f"{name} {rest[0]}".strip() if rest else name


class _SkippedProcess:
    returncode = 0
    pid = 0
    stdin = None

    def __init__(self, text: bool):
        self._empty = "" if text else b""
        self.stdout = None
        self.stderr = None

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0

    def communicate(self, input=None, timeout=None):
        return self._empty, self._empty

    def terminate(self):
        pass

    def kill(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class OfflineGuard:
    """Skip (or, when strict, refuse) every remote call while active."""

    def __init__(self, strict: bool = False, echo=print):
        self.strict = strict
        self.echo = echo
        self.skipped: list[str] = []
        self.started = time.time()
        self._saved: list[tuple[object, str, object]] = []

    def _record(self, what: str):
        if self.strict:
            raise RemoteCallBlocked(f"generate-only blocked: {what}")
        self.skipped.append(what)
        if self.echo:
            self.echo(f"[GENERATE-ONLY] skipped: {what}")

    def _patch(self, owner, name, replacement):
        self._saved.append((owner, name, getattr(owner, name)))
        setattr(owner, name, replacement)

    def __enter__(self):
        self.started = time.time()
        real_run = subprocess.run
        real_popen = subprocess.Popen
        real_check_output = subprocess.check_output
        real_check_call = subprocess.check_call
        real_call = subprocess.call
        real_system = os.system
        real_urlopen = urllib.request.urlopen

        def text_mode(kwargs):
            return bool(kwargs.get("text") or kwargs.get("universal_newlines") or kwargs.get("encoding"))

        def run(command, *args, **kwargs):
            if is_remote(command):
                self._record(describe(command))
                empty = "" if text_mode(kwargs) else b""
                return subprocess.CompletedProcess(command, 0, stdout=empty, stderr=empty)
            return real_run(command, *args, **kwargs)

        def popen(command, *args, **kwargs):
            if is_remote(command):
                self._record(describe(command))
                return _SkippedProcess(text_mode(kwargs))
            return real_popen(command, *args, **kwargs)

        def check_output(command, *args, **kwargs):
            if is_remote(command):
                self._record(describe(command))
                return "" if text_mode(kwargs) else b""
            return real_check_output(command, *args, **kwargs)

        def check_call(command, *args, **kwargs):
            if is_remote(command):
                self._record(describe(command))
                return 0
            return real_check_call(command, *args, **kwargs)

        def call(command, *args, **kwargs):
            if is_remote(command):
                self._record(describe(command))
                return 0
            return real_call(command, *args, **kwargs)

        def system(command):
            if is_remote(command):
                self._record(describe(command))
                return 0
            return real_system(command)

        def urlopen(url, *args, **kwargs):
            target = getattr(url, "full_url", url)
            host = urllib.parse.urlsplit(str(target)).netloc or str(target)
            self._record(f"http {host}")
            raise OSError("generate-only: network calls are skipped")

        self._patch(subprocess, "run", run)
        self._patch(subprocess, "Popen", popen)
        self._patch(subprocess, "check_output", check_output)
        self._patch(subprocess, "check_call", check_call)
        self._patch(subprocess, "call", call)
        self._patch(os, "system", system)
        self._patch(urllib.request, "urlopen", urlopen)
        try:
            import requests

            def request(session, method, url, *args, **kwargs):
                host = urllib.parse.urlsplit(str(url)).netloc or str(url)
                self._record(f"http {host}")
                raise requests.exceptions.ConnectionError("generate-only: network calls are skipped")

            self._patch(requests.sessions.Session, "request", request)
        except ImportError:
            pass
        return self

    def __exit__(self, *exc):
        while self._saved:
            owner, name, original = self._saved.pop()
            setattr(owner, name, original)
        return False


@contextmanager
def generate_only_environment(strict: bool = False, echo=print):
    """Point every tool at the placeholder kubeconfig and guard remote calls."""
    overrides = {"KUBECONFIG": str(PLACEHOLDER_KUBECONFIG), GENERATE_ONLY_ENV: "1"}
    previous = {name: os.environ.get(name) for name in overrides}
    os.environ.update(overrides)
    try:
        with OfflineGuard(strict=strict, echo=echo) as guard:
            yield guard
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def files_written_since(started: float, root: Path = PLATFORM_DIR) -> list[Path]:
    """Files under ``root`` created or changed since ``started``, relative to ``root``."""
    found: list[Path] = []
    for current, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIPPED_DIRS]
        for name in files:
            if name.endswith((".pyc", ".log")):
                continue
            path = Path(current) / name
            try:
                if path.stat().st_mtime >= started:
                    found.append(path.relative_to(root))
            except OSError:
                continue
    return sorted(found)


GENERATED_REPOS = Path("cli") / "state" / "generated"


def generated_repositories(root: Path = PLATFORM_DIR) -> dict[Path, int]:
    """Repository folders rendered by phase 3, with their file counts."""
    base = root / GENERATED_REPOS
    if not base.is_dir():
        return {}
    repos: dict[Path, int] = {}
    for customer_dir in sorted(p for p in base.iterdir() if p.is_dir()):
        for repo in sorted(p for p in customer_dir.iterdir() if p.is_dir()):
            repos[repo.relative_to(root)] = sum(1 for f in repo.rglob("*") if f.is_file())
    return repos


def group_files(paths: list[Path]) -> dict[str, list[Path]]:
    """Group generated files for the closing summary; repository scaffolding is listed separately."""
    groups: dict[str, list[Path]] = {}
    for path in paths:
        if path.parts[:3] == GENERATED_REPOS.parts:
            continue
        parts = path.parts
        if parts[:2] == ("cli", "state") and "secrets" in parts:
            key = "Secrets"
        elif parts[:1] == ("cli",):
            key = "Installer state"
        elif parts[:1] == ("terraform",):
            key = "Infrastructure (Terraform/Terragrunt inputs)"
        elif parts[:1] == ("charts",):
            key = "Kubernetes (Helm values and manifests)"
        else:
            key = "Other"
        groups.setdefault(key, []).append(path)
    return groups


def placeholder_sa_json() -> str:
    return PLACEHOLDER_SA_JSON.read_text()


__all__ = [
    "DEFAULT_STATE_FILE",
    "DEPLOY_STATE_FILE",
    "PLACEHOLDER_KUBECONFIG",
    "PLACEHOLDER_SA_JSON",
    "OfflineGuard",
    "RemoteCallBlocked",
    "describe",
    "files_written_since",
    "generated_repositories",
    "generate_only_environment",
    "group_files",
    "is_remote",
    "placeholder_sa_json",
]

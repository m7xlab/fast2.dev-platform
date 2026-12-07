#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fast2.dev — Host Preparation Utility
=====================================

Pure-Python, cross-platform precheck orchestrator for the fast2.dev
deployment CLI. Replaces the previous "run install-prerequisites.{sh,ps1}
manually before invoking cli.py" workflow.

Responsibilities
----------------
1. Detect the host platform (Linux / macOS / Windows, WSL2, container, CI).
2. Ensure a project-local virtualenv exists; if not, create one and
   re-exec the current script inside it (PEP 668 friendly — no
   ``--break-system-packages`` required).
3. Verify the Python interpreter itself meets the minimum version.
4. Verify every required Python package (from
   ``platform/requirements.txt`` and
   ``platform/cli/prerequisites/requirements.txt``) is importable.
   Missing packages are installed automatically with ``pip``.
5. Verify every required external tool (``kubectl``, ``gcloud``,
   ``terraform``, ``terragrunt``, ``helm``, ``git``, ``jq``, ``curl``,
   ``docker``) is on ``PATH`` and meets the pinned minimum version.
   Missing tools are reported; the user is asked before any
   non-pip install is attempted.
6. Render a single human-readable status table at the end of every
   run so the operator knows whether deployment can proceed.

Designed to be imported (the CLI calls :func:`run_precheck`) or
executed as a module::

    python -m platform.utils.host_prep check
    python -m platform.utils.host_prep install
    python -m platform.utils.host_prep install --only kubectl,helm
    python -m platform.utils.host_prep install --dry-run
    python -m platform.utils.host_prep ensure-venv
    python -m platform.utils.host_prep --json check

All operations are idempotent and re-runnable. The precheck is invoked
on every ``python cli.py`` launch; on a fully prepared host it takes
the fast path (one ``shutil.which`` per tool, <100 ms).
"""

from __future__ import annotations

import json
import os
import platform as _platform_mod
import re
import shutil
import subprocess
import sys
import venv
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

__all__ = [
    "PrereqStatus",
    "PlatformInfo",
    "PrecheckResult",
    "ToolSpec",
    "REQUIRED_TOOLS",
    "REQUIRED_PYTHON_MAJOR",
    "REQUIRED_PYTHON_MINOR",
    "VENV_DIR",
    "detect_platform",
    "check_python_runtime",
    "check_python_packages",
    "install_python_packages",
    "check_external_tools",
    "install_external_tool",
    "ensure_venv",
    "is_in_venv",
    "in_throwaway_env",
    "run_precheck",
]


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

REQUIRED_PYTHON_MAJOR = 3
REQUIRED_PYTHON_MINOR = 10

# Project-local venv path, resolved relative to the platform/ root (the
# directory holding cli.py). This is the same convention used by the
# existing `platform/.local_run.sh` helper and ignored by .gitignore
# (".venv/" is listed at the repo root).
VENV_DIR_NAME = ".venv"

# Resolve platform/ root from this file:
#   this file:   platform/cli/precheck.py
#   platform/:   platform/cli/../  -> platform/
PLATFORM_ROOT = Path(__file__).resolve().parent.parent
VENV_DIR = PLATFORM_ROOT / VENV_DIR_NAME

# Python requirements files the host_prep step must satisfy. Order is
# preserved when installing.
REQUIREMENTS_FILES: tuple[Path, ...] = (
    PLATFORM_ROOT / "requirements.txt",
    PLATFORM_ROOT / "cli" / "prerequisites" / "requirements.txt",
)

# Subprocess timeout (seconds) for any external probe. Keep short —
# a stuck `gcloud --version` should never hang the wizard.
PROBE_TIMEOUT_S = 15
# Longer timeout for actual installs (apt / brew can take a while).
INSTALL_TIMEOUT_S = 600


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class PlatformInfo:
    """Snapshot of the host's OS/arch/distribution context."""

    os: str  # "linux" | "darwin" | "windows" | "other"
    arch: str  # "amd64" | "arm64" | ...
    is_wsl: bool
    is_windows: bool
    is_macos: bool
    is_linux: bool
    distro_id: str  # e.g. "ubuntu", "debian", "centos", "fedora", "amzn", "arch", "linux"
    has_sudo: bool
    has_brew: bool
    has_choco: bool
    has_winget: bool
    has_apt: bool
    has_dnf: bool
    has_yum: bool
    in_container: bool
    in_ci: bool

    @property
    def short_label(self) -> str:
        bits = [self.os, self.arch]
        if self.is_wsl:
            bits.append("wsl")
        if self.in_container:
            bits.append("container")
        if self.in_ci:
            bits.append("ci")
        return "-".join(b for b in bits if b)


@dataclass
class PrereqStatus:
    """One row in the precheck status table."""

    tool: str
    category: str  # "runtime" | "python-package" | "tool"
    installed: bool
    version_ok: bool
    detected_version: str | None = None
    required_version: str | None = None
    path: str | None = None
    error: str | None = None
    install_hint: str | None = None  # human-readable manual command if applicable

    @property
    def ok(self) -> bool:
        """A status is "ok" if installed AND version meets requirement."""
        return self.installed and self.version_ok

    def to_row(self) -> str:
        """Format as a single status-table line."""
        if self.installed and self.version_ok:
            mark = "✅"
        elif self.installed and not self.version_ok:
            mark = "⚠️ "
        else:
            mark = "❌"
        ver = self.detected_version or ("installed" if self.installed else "not found")
        req = f" (need {self.required_version})" if self.required_version else ""
        where = f" [{self.path}]" if self.path else ""
        return f"  {mark} {self.tool:<18} {ver}{req}{where}"


@dataclass
class PrecheckResult:
    """Aggregate result of a full precheck run."""

    ready: bool
    statuses: list[PrereqStatus] = field(default_factory=list)
    actions_taken: list[str] = field(default_factory=list)
    missing_actionable: list[str] = field(default_factory=list)
    platform: PlatformInfo | None = None

    def missing(self) -> list[PrereqStatus]:
        return [s for s in self.statuses if not s.ok]

    def render_table(self) -> str:
        """Render the result as a multi-line status table."""
        lines = []
        by_cat: dict[str, list[PrereqStatus]] = {}
        for s in self.statuses:
            by_cat.setdefault(s.category, []).append(s)
        order = ("runtime", "python-package", "tool")
        for cat in order:
            if cat in by_cat:
                lines.append(f"  [{cat}]")
                for s in by_cat[cat]:
                    lines.append(s.to_row())
        if self.actions_taken:
            lines.append("")
            lines.append("  Actions taken:")
            for a in self.actions_taken:
                lines.append(f"    - {a}")
        if self.missing_actionable:
            lines.append("")
            lines.append("  Manual install hints:")
            for h in self.missing_actionable:
                lines.append(f"    - {h}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Tool registry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolSpec:
    """One external tool the platform needs."""

    name: str
    min_version: str | None  # None = presence only
    # Apt package name on Debian/Ubuntu (may be None for tools installed
    # from official scripts, e.g. kubectl, helm, terragrunt).
    apt_package: str | None = None
    # Brew formula/cask name on macOS.
    brew_package: str | None = None
    # Windows package manager name (choco or winget).
    choco_package: str | None = None
    winget_package: str | None = None
    # Direct download URL template (Python format placeholders:
    # {version}, {os}, {arch}). Used for tools that aren't in OS
    # package managers (terragrunt, helm as a fallback).
    download_url: str | None = None
    # Format of the download (None = single binary, "zip", "tar.gz").
    download_format: str | None = None
    # Path of the binary inside the archive. Defaults to ``name``.
    download_member: str | None = None
    # Pinned version for download_url templating. Used when the tool
    # has no package-manager version (e.g. terragrunt pins to 1.2.x).
    download_version: str | None = None
    # If True, the installer prefers direct download over package
    # managers even when an apt/brew/choco package exists. Set for
    # tools whose vendor sources are more reliable than the package
    # repos (HashiCorp, Google, Kubernetes all ship faster + have
    # fewer moving parts than their third-party apt repos).
    prefer_download: bool = False
    # Shell command used to extract version output. Default: "<name> --version".
    version_cmd: tuple[str, ...] = ()
    # Manual install hint shown to the user.
    install_hint: str = ""


# A single source of truth for the required-tool set. The Python-side
# installer consults this; the registry determines what the wizard checks.
REQUIRED_TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="kubectl",
        min_version=None,
        # Direct download from kubernetes.io (more reliable than the
        # third-party apt repo, which is missing on most distros).
        download_url=(
            "https://dl.k8s.io/release/v{version}/bin/{os}/{arch}/kubectl"
        ),
        download_version="1.30.0",
        prefer_download=True,
        install_hint="https://kubernetes.io/docs/tasks/tools/",
    ),
    ToolSpec(
        name="gcloud",
        min_version=None,
        # gcloud ships a single ~100MB tarball from dl.google.com.
        # The apt repo is well-known but slow; direct is faster and
        # doesn't need a third-party repo configured.
        download_url=(
            "https://dl.google.com/dl/cloudsdk/channels/rapid/downloads/"
            "google-cloud-cli-{version}-{os}-{arch}.{ext}"
        ),
        download_version="509.0.0",
        download_format="tar.gz",
        download_member="google-cloud-sdk/bin/gcloud",
        prefer_download=True,
        install_hint="On Windows, run inside WSL2 or "
        "https://cloud.google.com/sdk/docs/install",
    ),
    ToolSpec(
        name="terraform",
        min_version=None,
        # Direct zip from HashiCorp (apt repo for HashiCorp is not
        # always configured; this works on every distro).
        download_url=(
            "https://releases.hashicorp.com/terraform/{version}/"
            "terraform_{version}_{os}_{arch}.zip"
        ),
        download_version="1.9.8",
        download_format="zip",
        download_member="terraform",
        prefer_download=True,
        install_hint="https://developer.hashicorp.com/terraform/install",
    ),
    ToolSpec(
        name="terragrunt",
        min_version="1.2.0",
        download_url=(
            "https://github.com/gruntwork-io/terragrunt/releases/download/"
            "v{version}/terragrunt_{os}_{arch}"
        ),
        download_version="1.2.4",
        prefer_download=True,
        install_hint=(
            "https://terragrunt.gruntwork.io/docs/getting-started/install/"
        ),
    ),
    ToolSpec(
        name="helm",
        min_version=None,
        # Official tarball from get.helm.sh — single binary, works on
        # every distro. The get-helm-3 curl script also works but
        # piping curl | bash is harder to audit.
        download_url=(
            "https://get.helm.sh/helm-v{version}-{os}-{arch}.tar.gz"
        ),
        download_version="3.16.2",
        download_format="tar.gz",
        download_member="helm",
        prefer_download=True,
        install_hint="https://helm.sh/docs/intro/install/",
    ),
    ToolSpec(
        name="git",
        min_version=None,
        apt_package="git",
        brew_package="git",
        choco_package="git",
        install_hint="Install Git for Windows or use WSL2.",
    ),
    ToolSpec(
        name="jq",
        min_version=None,
        apt_package="jq",
        brew_package="jq",
        choco_package="jq",
        install_hint="https://jqlang.github.io/jq/download/",
    ),
    ToolSpec(
        name="curl",
        min_version=None,
        apt_package="curl",
        brew_package="curl",
        install_hint="Built-in to Windows 10+ and most Linux distros.",
    ),
    ToolSpec(
        name="docker",
        min_version=None,
        # On Debian/Ubuntu, prefer the official Docker repo; we still try
        # the distro package as a fallback path.
        apt_package="docker.io",
        brew_package="docker",
        choco_package="docker-desktop",
        install_hint="https://docs.docker.com/engine/install/",
    ),
)


# ---------------------------------------------------------------------------
# Platform detection
# ---------------------------------------------------------------------------


def _read_os_release() -> dict[str, str]:
    """Best-effort /etc/os-release reader; returns {} on Windows/macOS."""
    p = Path("/etc/os-release")
    if not p.is_file():
        return {}
    out: dict[str, str] = {}
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        return {}
    return out


def _is_wsl() -> bool:
    """Detect Windows Subsystem for Linux from inside the WSL guest."""
    if _platform_mod.system().lower() != "linux":
        return False
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSLENV"):
        return True
    try:
        release = Path("/proc/sys/kernel/osrelease").read_text().lower()
        return "microsoft" in release or "wsl" in release
    except OSError:
        return False


def _in_container() -> bool:
    """Detect common container markers."""
    if Path("/.dockerenv").exists():
        return True
    if Path("/run/.containerenv").exists():
        return True
    try:
        cgroup = Path("/proc/1/cgroup").read_text(errors="replace").lower()
    except OSError:
        cgroup = ""
    if any(tok in cgroup for tok in ("docker", "kubepods", "containerd")):
        return True
    return False


def _in_ci() -> bool:
    """Detect common CI environment variables."""
    return any(
        v in os.environ
        for v in (
            "CI",
            "GITHUB_ACTIONS",
            "GITLAB_CI",
            "CIRCLECI",
            "JENKINS_URL",
            "BUILDKITE",
            "TF_BUILD",
        )
    )


def detect_platform() -> PlatformInfo:
    """Inspect the host and return a :class:`PlatformInfo` snapshot."""
    sysname = _platform_mod.system().lower()
    is_windows = sysname == "windows"
    is_macos = sysname == "darwin"
    is_linux = sysname == "linux"
    is_wsl = _is_wsl() and is_linux
    arch = _platform_mod.machine().lower() or "unknown"
    osrel = _read_os_release()
    distro_id = osrel.get("ID", "linux" if is_linux else sysname)

    def _have(cmd: str) -> bool:
        return shutil.which(cmd) is not None

    # is_wsl Linux shells can use sudo; native Windows cannot use sudo.
    has_sudo = is_linux and _have("sudo")
    return PlatformInfo(
        os="windows" if is_windows else ("darwin" if is_macos else ("linux" if is_linux else "other")),
        arch=arch,
        is_wsl=is_wsl,
        is_windows=is_windows,
        is_macos=is_macos,
        is_linux=is_linux,
        distro_id=distro_id,
        has_sudo=has_sudo,
        has_brew=is_macos and _have("brew"),
        has_choco=is_windows and _have("choco"),
        has_winget=is_windows and _have("winget"),
        has_apt=is_linux and _have("apt-get"),
        has_dnf=is_linux and _have("dnf"),
        has_yum=is_linux and _have("yum"),
        in_container=_in_container(),
        in_ci=_in_ci(),
    )


# ---------------------------------------------------------------------------
# Version parsing
# ---------------------------------------------------------------------------


_SEMVER_RE = re.compile(r"v?(\d+)\.(\d+)(?:\.(\d+))?")


def _parse_version(text: str) -> str | None:
    """Extract the first X.Y.Z-ish version from arbitrary text."""
    if not text:
        return None
    m = _SEMVER_RE.search(text)
    if not m:
        return None
    major, minor, patch = m.group(1), m.group(2), m.group(3) or "0"
    return f"{major}.{minor}.{patch}"


def _version_ge(actual: str | None, required: str) -> bool:
    """Return True if ``actual >= required``. Both are X.Y.Z-ish."""
    if not actual:
        return False
    a = [int(x) for x in actual.split(".")]
    r = [int(x) for x in required.split(".")]
    while len(a) < 3:
        a.append(0)
    while len(r) < 3:
        r.append(0)
    return a[:3] >= r[:3]


# ---------------------------------------------------------------------------
# Venv helpers
# ---------------------------------------------------------------------------


def is_in_venv() -> bool:
    """True if the current Python is running inside *any* virtualenv.

    Detects both stdlib ``venv`` (sys.real_prefix set) and the
    ``virtualenv`` package (sys.base_prefix != sys.prefix)."""
    return getattr(sys, "real_prefix", None) is not None or (
        sys.base_prefix != sys.prefix
    )


def in_throwaway_env(info: PlatformInfo | None = None) -> bool:
    """True when a venv is not required (Docker, CI, throwaway VM).

    Inside a container or CI runner the system Python is already
    throwaway, so we skip the auto-create flow and just install
    packages directly with ``pip``.
    """
    info = info or detect_platform()
    return info.in_container or info.in_ci


def _venv_python(venv_dir: Path) -> Path:
    """Resolve the python executable inside ``venv_dir``."""
    if _platform_mod.system().lower() == "windows":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _run_venv_builder(venv_dir: Path) -> None:
    """Create a venv at ``venv_dir`` using the stdlib ``venv`` module."""
    builder = venv.EnvBuilder(
        system_site_packages=False,
        clear=False,
        symlinks=True,
        upgrade=False,
        with_pip=True,
        prompt="fast2dev",
    )
    builder.create(str(venv_dir))


def ensure_venv(venv_dir: Path | None = None, *, force: bool = False) -> Path | None:
    """Ensure a project venv exists; return its Python interpreter.

    If we are already inside a venv, return ``None`` (the caller should
    use the running interpreter). If we are outside a venv and the
    host is a throwaway environment (Docker, CI), also return ``None``
    — the caller should just ``pip install`` into the system Python.
    Otherwise create the venv at ``venv_dir`` (default:
    ``platform/.venv``) and return its Python path.
    """
    if is_in_venv():
        return None
    info = detect_platform()
    if in_throwaway_env(info):
        return None
    target = Path(venv_dir) if venv_dir else VENV_DIR
    if target.exists() and not force:
        py = _venv_python(target)
        if py.is_file():
            return py
    target.parent.mkdir(parents=True, exist_ok=True)
    print(f"[fast2dev] Creating virtualenv at {target} ...")
    _run_venv_builder(target)
    py = _venv_python(target)
    if not py.is_file():
        raise RuntimeError(
            f"venv was created at {target} but python executable not found at {py}"
        )
    return py


def reexec_in_venv(venv_python: Path, argv: list[str]) -> int:
    """Re-exec the current process inside the venv Python. Does not return.

    ``argv[0]`` is conventionally the script path the Python
    interpreter is running. We need to build a fresh argv for the
    child that follows the standard CPython layout::

        [python_executable, script_path, *script_args]

    ``os.execv`` replaces the process image so the call does not
    return on the happy path.
    """
    # Build the new argv: [python, script, ...args]
    script = argv[0] if argv else "python"
    rest = list(argv[1:])
    new_argv = [str(venv_python), script, *rest]
    print(f"[fast2dev] Re-launching inside venv: {' '.join(new_argv)}")
    flush = getattr(sys.stdout, "flush", None)
    if callable(flush):
        flush()
    os.execv(str(venv_python), new_argv)
    # Unreachable: os.execv replaces the process image. Returning a
    # sentinel keeps the type-checker happy.
    return 0  # pragma: no cover


def maybe_reexec_in_venv(argv: list[str] | None = None) -> None:
    """Ensure we're running inside the project venv.

    Behavior:
    - If already in any venv: return (no-op).
    - If in a throwaway env (Docker/CI): return (no-op).
    - If ``platform/.venv`` exists and contains a working Python: re-exec into it.
    - Otherwise: create ``platform/.venv`` and re-exec into it.

    Re-exec replaces the current process image via ``os.execv`` so this
    function does not return on the happy path. If something goes wrong
    (e.g. venv can't be created), it raises ``RuntimeError`` so the
    caller can show a useful error.
    """
    if is_in_venv():
        return
    info = detect_platform()
    if in_throwaway_env(info):
        return
    argv = argv if argv is not None else sys.argv
    venv_py = ensure_venv(force=False)
    if venv_py is None:
        # ensure_venv returned None even though we're not in a venv
        # and not in a throwaway env. That means the venv was
        # already in place. Re-derive the python.
        venv_py = _venv_python(VENV_DIR)
        if not venv_py.is_file():
            raise RuntimeError(
                f"Project venv directory exists at {VENV_DIR} but no python "
                f"executable was found at {venv_py}. Re-create it with: "
                f"`python -m venv {VENV_DIR}`."
            )
    reexec_in_venv(venv_py, argv)


# ---------------------------------------------------------------------------
# Python runtime + package checks
# ---------------------------------------------------------------------------


def check_python_runtime() -> PrereqStatus:
    """Check the current Python interpreter meets the minimum version."""
    vi = sys.version_info
    actual = f"{vi.major}.{vi.minor}.{vi.micro}"
    required = f"{REQUIRED_PYTHON_MAJOR}.{REQUIRED_PYTHON_MINOR}.0"
    ok = (vi.major, vi.minor) >= (REQUIRED_PYTHON_MAJOR, REQUIRED_PYTHON_MINOR)
    return PrereqStatus(
        tool="python",
        category="runtime",
        installed=True,
        version_ok=ok,
        detected_version=actual,
        required_version=f">={REQUIRED_PYTHON_MAJOR}.{REQUIRED_PYTHON_MINOR}",
        path=sys.executable,
        error=None if ok else f"Python {REQUIRED_PYTHON_MAJOR}.{REQUIRED_PYTHON_MINOR}+ required",
    )


def _pip_show(pkg: str) -> tuple[bool, str | None]:
    """Return (installed, version) for a single distribution name."""
    try:
        from importlib import metadata  # py3.8+
    except ImportError:  # pragma: no cover
        import importlib_metadata as metadata  # type: ignore
    try:
        dist = metadata.distribution(pkg)
    except metadata.PackageNotFoundError:
        return False, None
    return True, dist.version


def _req_names(path: Path) -> list[str]:
    """Parse a requirements file, returning a list of distribution names.

    Strips version specifiers, comments, and `-r` / `--hash` lines.
    """
    if not path.is_file():
        return []
    out: list[str] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        if line.startswith("--"):
            continue
        # Drop inline comments and extras extras[foo]==1.0  ->  extras
        name = re.split(r"[#\s>=<~!\[]", line, 1)[0].strip()
        if name:
            out.append(name)
    return out


def check_python_packages(
    requirements_files: Iterable[Path] = REQUIREMENTS_FILES,
) -> list[PrereqStatus]:
    """Check every package listed in ``requirements_files`` is importable."""
    results: list[PrereqStatus] = []
    seen: set[str] = set()
    files = list(requirements_files)
    if not any(p.is_file() for p in files):
        return results
    for fpath in files:
        if not fpath.is_file():
            continue
        for name in _req_names(fpath):
            key = name.lower().replace("_", "-")
            if key in seen:
                continue
            seen.add(key)
            ok, ver = _pip_show(name)
            results.append(
                PrereqStatus(
                    tool=name,
                    category="python-package",
                    installed=ok,
                    version_ok=ok,  # we don't enforce a version; presence is enough
                    detected_version=ver,
                    required_version=None,
                    path=None,
                    error=None if ok else f"{name} not installed in {sys.prefix}",
                    install_hint=f"{sys.executable} -m pip install {name}",
                )
            )
    return results


def install_python_packages(
    requirements_files: Iterable[Path] = REQUIREMENTS_FILES,
) -> list[str]:
    """Install every package in the given requirements files. Returns actions taken."""
    actions: list[str] = []
    files = [p for p in requirements_files if p.is_file()]
    if not files:
        return actions
    # Upgrade pip + setuptools + wheel first to avoid PEP 517 issues.
    base = [sys.executable, "-m", "pip", "install", "--upgrade",
            "pip", "setuptools", "wheel"]
    print(f"[fast2dev] Upgrading pip/setuptools/wheel ...")
    subprocess.run(base, check=True, timeout=INSTALL_TIMEOUT_S,
                   stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    actions.append("upgraded pip/setuptools/wheel")
    for fpath in files:
        try:
            rel = fpath.relative_to(PLATFORM_ROOT)
        except ValueError:
            # Path lives outside the platform/ root (e.g. a test fixture
            # in /tmp). Fall back to the bare filename for logging.
            rel = Path(fpath.name)
        print(f"[fast2dev] Installing Python packages from {rel} ...")
        cmd = [sys.executable, "-m", "pip", "install",
               "--progress-bar", "off", "-r", str(fpath)]
        # Stream pip output live so long resolves/builds don't look hung,
        # while keeping the tail for the error message.
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        lines: list[str] = []
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                print(f"    {line.rstrip()}", flush=True)
                lines.append(line.rstrip())
            returncode = proc.wait(timeout=INSTALL_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise
        if returncode != 0:
            # Surface the last 20 lines of pip output so the user can
            # see the real error (missing system libs, version conflict,
            # etc.) instead of an opaque CalledProcessError.
            tail = "\n".join(lines[-20:])
            raise RuntimeError(
                f"pip install -r {rel} failed (exit {returncode}).\n"
                f"Last output:\n{tail}"
            )
        actions.append(f"pip install -r {rel}")
    return actions


# ---------------------------------------------------------------------------
# External tool checks + install
# ---------------------------------------------------------------------------


def _run(cmd: list[str], timeout: int = PROBE_TIMEOUT_S) -> subprocess.CompletedProcess:
    """Run a short probe, swallowing output. Never raises."""
    try:
        return subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        return subprocess.CompletedProcess(cmd, returncode=-1, stdout="", stderr=str(exc))


def _detect_os_token(info: PlatformInfo) -> str:
    """Map our PlatformInfo into the tokens our download URLs expect."""
    if info.is_macos:
        return "darwin"
    if info.is_windows and not info.is_wsl:
        return "windows"
    return "linux"


def _detect_arch_token(info: PlatformInfo) -> str:
    a = info.arch
    if a in ("x86_64", "amd64"):
        return "amd64"
    if a in ("aarch64", "arm64"):
        return "arm64"
    return a


# Directories we additionally probe for tool binaries. The installer
# falls back to ``~/.local/bin`` when ``/usr/local/bin`` isn't writable
# (e.g. when not running as root), and several common tools (gcloud,
# brew, snap, choco) install to other well-known locations that may
# not be on $PATH for the current shell. Probing them here means the
# precheck sees tools the user can already run in their terminal even
# though the bootstrap process inherited a shorter PATH.
_EXTRA_TOOL_SEARCH_PATHS: tuple[str, ...] = (
    str(Path.home() / ".local" / "bin"),
    str(Path.home() / "bin"),
    "/opt/google-cloud-sdk/bin",
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "/snap/bin",
    r"C:\Program Files\Google\Cloud SDK\google-cloud-sdk\bin",
    r"C:\ProgramData\chocolatey\bin",
    r"C:\Program Files\Git\cmd",
)


def _which_with_extra_paths(name: str) -> str | None:
    """``shutil.which`` plus an explicit probe of common install locations.

    On a fresh host the precheck will often install a tool to
    ``~/.local/bin`` (because the user isn't root) or to a vendor
    location like ``/opt/google-cloud-sdk/bin`` (because that's
    where the gcloud installer puts it). Neither is always on $PATH
    for the current shell, which would otherwise make the post-install
    re-check spuriously report the tool as missing.
    """
    # 1) the canonical $PATH lookup
    found = shutil.which(name)
    if found:
        return found
    # 2) probe known extra locations
    for directory in _EXTRA_TOOL_SEARCH_PATHS:
        candidate = Path(directory) / (name + (".exe" if os.name == "nt" else ""))
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _extend_path_for_current_process(directory: str) -> None:
    """Prepend ``directory`` to ``$PATH`` so the current process sees it.

    The installer uses this after writing a binary so that the
    re-check (and any subsequent in-process subprocess calls) find
    the newly-installed tool without needing a shell restart.
    """
    if not directory:
        return
    current = os.environ.get("PATH", "")
    parts = current.split(os.pathsep) if current else []
    if directory in parts:
        return
    os.environ["PATH"] = directory + (os.pathsep + current if current else "")


def check_external_tools(
    tools: Iterable[ToolSpec] = REQUIRED_TOOLS,
) -> list[PrereqStatus]:
    """Probe every required external tool for presence + minimum version."""
    results: list[PrereqStatus] = []
    for spec in tools:
        path = _which_with_extra_paths(spec.name)
        if not path:
            results.append(
                PrereqStatus(
                    tool=spec.name,
                    category="tool",
                    installed=False,
                    version_ok=False,
                    detected_version=None,
                    required_version=spec.min_version,
                    path=None,
                    error=f"{spec.name} not found on PATH or common install locations",
                    install_hint=spec.install_hint or f"Install {spec.name}",
                )
            )
            continue
        cmd = list(spec.version_cmd) if spec.version_cmd else [spec.name, "--version"]
        proc = _run(cmd)
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        detected = _parse_version(out)
        if spec.min_version is None:
            ok = True
        else:
            ok = _version_ge(detected, spec.min_version)
        results.append(
            PrereqStatus(
                tool=spec.name,
                category="tool",
                installed=True,
                version_ok=ok,
                detected_version=detected or out.splitlines()[0][:40] if out else None,
                required_version=spec.min_version,
                path=path,
                error=None if ok else (
                    f"{spec.name} {detected} < required {spec.min_version}"
                    if detected else f"could not parse {spec.name} version from output"
                ),
                install_hint=None,
            )
        )
    return results


_GKE_PLUGIN = "gke-gcloud-auth-plugin"


def _gcloud_sdk_bin_dirs() -> list[Path]:
    """Directories where the gcloud SDK keeps its bundled binaries.

    Resolves the real location of `gcloud` (following Homebrew/snap
    symlinks) plus well-known SDK install roots.
    """
    dirs: list[Path] = []
    gcloud = _which_with_extra_paths("gcloud")
    if gcloud:
        dirs.append(Path(os.path.realpath(gcloud)).parent)
    proc = _run(["gcloud", "info", "--format=value(installation.sdk_root)"]) if gcloud else None
    if proc is not None and proc.returncode == 0 and proc.stdout.strip():
        dirs.append(Path(proc.stdout.strip()) / "bin")
    home = Path.home()
    dirs += [
        Path("/opt/homebrew/share/google-cloud-sdk/bin"),
        Path("/usr/local/share/google-cloud-sdk/bin"),
        Path("/opt/homebrew/Caskroom/google-cloud-sdk/latest/google-cloud-sdk/bin"),
        Path("/usr/local/Caskroom/google-cloud-sdk/latest/google-cloud-sdk/bin"),
        home / "google-cloud-sdk" / "bin",
        Path("/opt/google-cloud-sdk/bin"),
        Path("/usr/lib/google-cloud-sdk/bin"),
        Path("/snap/google-cloud-cli/current/bin"),
    ]
    seen: set[str] = set()
    out: list[Path] = []
    for d in dirs:
        if str(d) not in seen:
            seen.add(str(d))
            out.append(d)
    return out


def _find_gke_plugin() -> str | None:
    found = shutil.which(_GKE_PLUGIN)
    if found:
        return found
    exe = _GKE_PLUGIN + (".exe" if os.name == "nt" else "")
    for d in _gcloud_sdk_bin_dirs():
        cand = d / exe
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def _link_onto_path(target: str) -> str | None:
    """Symlink ``target`` into a directory that is on the user's PATH.

    Prefers the directory where `gcloud` itself is linked (e.g.
    /opt/homebrew/bin), falling back to ~/.local/bin. Returns the link
    path, or None if no writable PATH directory was found.
    """
    if os.name == "nt":
        return None
    # Must be called BEFORE the plugin dir is added to this process's PATH,
    # otherwise `which gcloud` may resolve inside the SDK dir itself.
    target_real = os.path.realpath(target)
    target_dir = os.path.realpath(os.path.dirname(target))
    path_dirs = os.environ.get("PATH", "").split(os.pathsep)
    candidates: list[Path] = []
    gcloud_link = shutil.which("gcloud")
    if gcloud_link:
        candidates.append(Path(gcloud_link).parent)
    candidates.append(Path.home() / ".local" / "bin")
    for d in candidates:
        if str(d) not in path_dirs or os.path.realpath(d) == target_dir:
            continue  # not on PATH, or the plugin's own dir (would self-link)
        link = d / _GKE_PLUGIN
        try:
            if link.is_symlink():
                if os.path.realpath(link) == target_real:
                    return str(link)  # already correct
                link.unlink()  # stale/broken symlink only
            elif link.exists():
                continue  # a real file: never overwrite
            d.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target_real)
            return str(link)
        except OSError:
            continue
    return None


def ensure_gke_auth_plugin(actions: list[str], *, dry_run: bool = False) -> PrereqStatus:
    """Make sure ``gke-gcloud-auth-plugin`` is installed and callable.

    1. Look on PATH and inside the gcloud SDK bin directories.
    2. If missing, install it via ``gcloud components install``
       (falls back to a hint for apt/snap-managed SDKs).
    3. If found outside PATH, prepend its directory to this process's
       PATH (so kubectl/helm subprocesses work immediately) and symlink
       it into a PATH directory so the user's shell works too.
    """
    def status(ok: bool, path: str | None, error: str | None, hint: str | None) -> PrereqStatus:
        return PrereqStatus(
            tool=_GKE_PLUGIN, category="tool", installed=path is not None,
            version_ok=ok, detected_version=None, required_version=None,
            path=path, error=error, install_hint=hint,
        )

    manual_hint = (
        "gcloud components install gke-gcloud-auth-plugin  "
        "(apt: sudo apt-get install google-cloud-cli-gke-gcloud-auth-plugin)"
    )
    plugin = _find_gke_plugin()
    if plugin is None:
        if not _which_with_extra_paths("gcloud"):
            return status(False, None, "gcloud not installed", manual_hint)
        if dry_run:
            actions.append(f"[dry-run] would install {_GKE_PLUGIN}")
            return status(False, None, f"{_GKE_PLUGIN} not installed", manual_hint)
        print(f"[fast2dev] Installing {_GKE_PLUGIN} via gcloud components ...")
        proc = _run(
            ["gcloud", "components", "install", _GKE_PLUGIN, "--quiet"],
            timeout=INSTALL_TIMEOUT_S,
        )
        if proc.returncode != 0:
            tail = ((proc.stdout or "") + (proc.stderr or "")).strip().splitlines()[-3:]
            return status(False, None, " / ".join(tail) or "install failed", manual_hint)
        actions.append(f"installed {_GKE_PLUGIN}")
        plugin = _find_gke_plugin()
        if plugin is None:
            return status(False, None, f"{_GKE_PLUGIN} installed but not found", manual_hint)

    if shutil.which(_GKE_PLUGIN) is None:
        plugin_dir = str(Path(plugin).parent)
        link = None if dry_run else _link_onto_path(plugin)
        # Always expose it to this process (kubectl/helm subprocesses).
        _extend_path_for_current_process(plugin_dir)
        if not dry_run:
            if link:
                actions.append(f"linked {_GKE_PLUGIN} -> {link}")
                print(f"[fast2dev] Linked {_GKE_PLUGIN} into {Path(link).parent} (it was not on PATH)")
            else:
                print(
                    f"[fast2dev] {_GKE_PLUGIN} found at {plugin} but not on your PATH. "
                    f'Add to your shell profile: export PATH="{plugin_dir}:$PATH"'
                )
    return status(True, plugin, None, None)


def _resolve_download_url(spec: ToolSpec, os_token: str, arch_token: str) -> str | None:
    """Build the concrete download URL for a tool on this host.

    Returns None if the tool has no ``download_url`` template. The
    placeholders substituted are ``{version}``, ``{os}``, ``{arch}``,
    and ``{ext}`` (set to ``"tar.gz"`` on Unix, ``"zip"`` on Windows).
    """
    if not spec.download_url:
        return None
    version = spec.download_version or spec.min_version or "latest"
    ext = "zip" if os_token == "windows" else "tar.gz"
    return spec.download_url.format(
        version=version, os=os_token, arch=arch_token, ext=ext,
    )


def install_external_tool(
    spec: ToolSpec,
    info: PlatformInfo | None = None,
    *,
    dry_run: bool = False,
) -> bool:
    """Install a single external tool. Returns True on success.

    Strategy (in order, depending on platform and ``spec.prefer_download``):
    - Tools with ``prefer_download=True`` (terraform, kubectl, gcloud,
      helm, terragrunt): try direct download from the vendor's
      official URL first, then fall back to the OS package manager.
    - Tools without ``prefer_download`` (git, jq, curl, docker): try
      the OS package manager first (apt / brew / choco / winget),
      since these are always in the distro's core repos and don't
      need a third-party repo to be configured.
    - Windows: package manager (choco/winget) is always tried first;
      the user is told to use WSL2 if the tool has no Windows story.
    """
    info = info or detect_platform()
    os_token = _detect_os_token(info)
    arch_token = _detect_arch_token(info)

    def _run_privileged(cmd: list[str]) -> bool:
        if dry_run:
            print(f"[dry-run] would run: {' '.join(cmd)}")
            return True
        print(f"[fast2dev] Running: {' '.join(cmd)}")
        try:
            proc = subprocess.run(cmd, check=False, timeout=INSTALL_TIMEOUT_S)
            return proc.returncode == 0
        except (subprocess.SubprocessError, OSError) as exc:
            print(f"[fast2dev] install failed: {exc}")
            return False

    def _try_download() -> bool:
        url = _resolve_download_url(spec, os_token, arch_token)
        if not url:
            return False
        return _download_and_install_binary(
            spec.name, url,
            dry_run=dry_run,
            archive=spec.download_format,
            archive_member=spec.download_member,
        )

    # Linux / WSL ------------------------------------------------------------
    if info.is_linux:
        if spec.prefer_download:
            if _try_download():
                return True
            # fall through to apt
        if spec.apt_package and info.has_apt:
            sudo = [] if os.geteuid() == 0 else ["sudo"]
            cmd = [*sudo, "apt-get", "install", "-y", spec.apt_package]
            if _run_privileged(cmd):
                return True
        if _try_download():
            return True
        return False

    # macOS ------------------------------------------------------------------
    if info.is_macos:
        if spec.prefer_download:
            if _try_download():
                return True
        if spec.brew_package and info.has_brew:
            if _run_privileged(["brew", "install", spec.brew_package]):
                return True
        if _try_download():
            return True
        return False

    # Windows (non-WSL) ------------------------------------------------------
    if info.is_windows:
        if spec.choco_package and info.has_choco:
            if _run_privileged(["choco", "install", "-y", spec.choco_package]):
                return True
        if spec.winget_package and info.has_winget:
            if _run_privileged([
                "winget", "install", "--id", spec.winget_package, "-e",
                "--accept-package-agreements", "--accept-source-agreements",
            ]):
                return True
        # gcloud, terragrunt, kubectl have no clean Windows story; tell the user.
        print(
            f"[fast2dev] {spec.name} is best installed inside WSL2 on Windows. "
            f"Hint: {spec.install_hint}"
        )
        return False

    print(f"[fast2dev] Unsupported OS for {spec.name}: {info.os}")
    return False


def _download_and_install_binary(
    name: str, url: str, *, dry_run: bool = False,
    archive: str | None = None,
    archive_member: str | None = None,
) -> bool:
    """Download a tool from ``url`` and install it to /usr/local/bin
    (or ``~/.local/bin`` if not running as root).

    Parameters
    ----------
    name : str
        Final name to install the binary as (e.g. ``kubectl``).
    url : str
        Direct download URL.
    archive : str, optional
        Set to ``"zip"`` or ``"tar.gz"`` if the URL serves an archive
        rather than a single binary. The archive will be downloaded,
        the member that contains the binary will be extracted.
    archive_member : str, optional
        The path of the binary inside the archive (e.g. ``terraform``).
        If not given, defaults to ``name``.

    Why this exists: apt repos for HashiCorp, Google, and Kubernetes
    are not always configured on a clean host, leading to
    ``E: Unable to locate package terraform`` style failures. Direct
    downloads from the official sources are distro-agnostic, don't
    need sudo for the network step, and install to the same path
    apt would have.
    """
    if dry_run:
        kind = f" (extract {archive_member or name} from {archive})" if archive else ""
        print(f"[dry-run] would download {url} and install as {name}{kind}")
        return True

    import tempfile
    import urllib.request
    import zipfile

    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        print(f"[fast2dev] Downloading {url} ...")
        try:
            with urllib.request.urlopen(url, timeout=INSTALL_TIMEOUT_S) as resp:
                payload = resp.read()
        except (OSError, urllib.error.URLError) as exc:
            print(f"[fast2dev] download failed: {exc}")
            return False

        if archive == "zip":
            archive_path = work / "archive.zip"
            archive_path.write_bytes(payload)
            member = archive_member or name
            try:
                with zipfile.ZipFile(archive_path) as zf:
                    binary_bytes = zf.read(member)
            except (zipfile.BadZipFile, KeyError) as exc:
                print(f"[fast2dev] zip extract failed: {exc}")
                return False
        elif archive == "tar.gz":
            import tarfile
            archive_path = work / "archive.tar.gz"
            archive_path.write_bytes(payload)
            member = archive_member or name
            try:
                with tarfile.open(archive_path, "r:gz") as tf:
                    found = None
                    for m in tf.getmembers():
                        if m.name.endswith(member) and m.isfile():
                            found = m
                            break
                    if found is None:
                        print(f"[fast2dev] could not find {member!r} in tarball")
                        return False
                    binary_bytes = tf.extractfile(found).read()
            except (tarfile.TarError, KeyError) as exc:
                print(f"[fast2dev] tar.gz extract failed: {exc}")
                return False
        else:
            # Single binary download (e.g. terragrunt, kubectl, helm).
            binary_bytes = payload

        if os.geteuid() == 0:
            dest = Path("/usr/local/bin") / name
            dest.write_bytes(binary_bytes)
            dest.chmod(0o755)
            print(f"[fast2dev] installed to {dest}")
        else:
            user_bin = Path.home() / ".local" / "bin"
            user_bin.mkdir(parents=True, exist_ok=True)
            dest = user_bin / name
            dest.write_bytes(binary_bytes)
            dest.chmod(0o755)
            print(f"[fast2dev] installed to {dest} (add {user_bin} to PATH if not already)")
            # Expose the new location to the current process so the
            # post-install re-check (and any in-process subprocess) sees
            # the tool without requiring a shell restart.
            _extend_path_for_current_process(str(user_bin))
        return True


# ---------------------------------------------------------------------------
# Top-level precheck orchestrator
# ---------------------------------------------------------------------------


def run_precheck(
    *,
    interactive: bool = True,
    auto_install_python: bool = True,
    auto_install_tools: bool = False,
    only: Iterable[str] | None = None,
    dry_run: bool = False,
) -> PrecheckResult:
    """Run the full precheck: venv -> python runtime -> pip pkgs -> external tools.

    On a fully prepared host this takes the fast path: <100 ms, no
    prompts, no installs. On a missing-prereq host it installs Python
    packages silently (if ``auto_install_python``) and prompts for
    external tools (if ``interactive``), or auto-installs them if
    ``auto_install_tools`` is set.

    Returns a :class:`PrecheckResult` so the caller can decide what
    to do next (e.g. the CLI proceeds to Phase 1 if ``ready``).
    """
    info = detect_platform()
    actions: list[str] = []
    statuses: list[PrereqStatus] = []

    # Runtime check first — if Python itself is too old, nothing else matters.
    py_status = check_python_runtime()
    statuses.append(py_status)
    if not py_status.ok:
        return PrecheckResult(
            ready=False,
            statuses=statuses,
            actions_taken=actions,
            missing_actionable=[
                f"Python {REQUIRED_PYTHON_MAJOR}.{REQUIRED_PYTHON_MINOR}+ is required "
                f"(found {py_status.detected_version}). Install from https://python.org"
            ],
            platform=info,
        )

    # Python packages.
    py_pkg_statuses = check_python_packages()
    missing_py = [s for s in py_pkg_statuses if not s.ok]
    if missing_py and auto_install_python:
        actions.extend(install_python_packages())
        # Re-check after install.
        py_pkg_statuses = check_python_packages()
    statuses.extend(py_pkg_statuses)

    # External tools.
    tool_statuses = check_external_tools()
    only_set = {x.strip() for x in only} if only else None
    targets = [
        s for s in tool_statuses
        if (only_set is None or s.tool in only_set) and not s.ok
    ]
    if targets and (auto_install_tools or interactive):
        # Build the install list from the registry.
        specs_by_name = {t.name: t for t in REQUIRED_TOOLS}
        for s in targets:
            spec = specs_by_name.get(s.tool)
            if not spec:
                continue
            proceed = True
            if interactive and not auto_install_tools:
                ans = _prompt_yes_no(
                    f"Install {s.tool}? [Y/n] (or 'm' to see the manual command)"
                )
                if ans == "no":
                    proceed = False
                elif ans == "manual":
                    print(f"  {s.install_hint or f'install {s.tool} manually'}")
                    proceed = False
            if not proceed:
                continue
            if install_external_tool(spec, info=info, dry_run=dry_run):
                actions.append(f"installed {s.tool}")
        # Re-check after installs.
        tool_statuses = check_external_tools()
    statuses.extend(tool_statuses)

    # kubectl needs gke-gcloud-auth-plugin for GKE kubeconfigs. It ships
    # inside the gcloud SDK but is often not on PATH (e.g. Homebrew only
    # links `gcloud`), so locate/install it and expose it automatically.
    if only_set is None or "gke-gcloud-auth-plugin" in only_set:
        statuses.append(ensure_gke_auth_plugin(actions, dry_run=dry_run))

    missing = [s for s in statuses if not s.ok]
    hints = [s.install_hint for s in missing if s.install_hint]
    return PrecheckResult(
        ready=not missing,
        statuses=statuses,
        actions_taken=actions,
        missing_actionable=hints,
        platform=info,
    )


# ---------------------------------------------------------------------------
# User prompt helper
# ---------------------------------------------------------------------------


def _prompt_yes_no(question: str) -> str:
    """Prompt yes/no/manual in a way that works in any terminal.

    Returns one of: "yes", "no", "manual". Falls back to "no" on EOF.
    Uses stdin.readline so the import of readline is lazy and doesn't
    require a TTY in tests.
    """
    try:
        print(f"[fast2dev] {question}")
        sys.stdout.flush()
        line = sys.stdin.readline()
    except (EOFError, KeyboardInterrupt):
        return "no"
    if not line:
        return "no"
    s = line.strip().lower()
    if s in ("", "y", "yes"):
        return "yes"
    if s == "m":
        return "manual"
    return "no"


# ---------------------------------------------------------------------------
# JSON serialization helper
# ---------------------------------------------------------------------------


def result_to_json(result: PrecheckResult) -> str:
    """Render a :class:`PrecheckResult` as JSON. Excludes non-serializable fields."""
    payload = {
        "ready": result.ready,
        "actions_taken": result.actions_taken,
        "missing_actionable": result.missing_actionable,
        "platform": asdict(result.platform) if result.platform else None,
        "statuses": [asdict(s) for s in result.statuses],
    }
    return json.dumps(payload, indent=2, default=str)


# ---------------------------------------------------------------------------
# Module CLI
# ---------------------------------------------------------------------------


def _print_table(result: PrecheckResult) -> None:
    """Render the result to stdout in the standard text form."""
    print(f"[fast2dev] Host precheck ({result.platform.short_label if result.platform else 'unknown'}):")
    print(result.render_table())
    if result.ready:
        print("[fast2dev] ✅ host ready. You can proceed with platform deployment.")
    else:
        print("[fast2dev] ❌ host NOT ready. Install the items above, or re-run with --auto-install-prereqs.")


def _module_main(argv: list[str] | None = None) -> int:
    """Entry point for ``python -m platform.utils.host_prep``."""
    import argparse

    # Common args shared with the ``install`` subparser (subparsers
    # don't inherit parent args in argparse without ``parents=``).
    _common = argparse.ArgumentParser(add_help=False)
    _common.add_argument("--json", action="store_true",
                         help="emit result as JSON instead of a status table")
    _common.add_argument("--auto-install-python", action="store_true", default=True,
                         help="auto-install missing Python packages (default: true)")
    _common.add_argument("--no-auto-install-python", dest="auto_install_python",
                         action="store_false")
    _common.add_argument("--auto-install-prereqs", action="store_true",
                         help="auto-install external tools as well (no prompts)")
    _common.add_argument("--dry-run", action="store_true",
                         help="print install commands but don't change the host")
    _common.add_argument("--only", default=None,
                         help="comma-separated tool names to restrict install to "
                              "(e.g. kubectl,helm)")

    parser = argparse.ArgumentParser(
        prog="python -m platform.utils.host_prep",
        description="fast2.dev host precheck (Python runtime, pip packages, external tools).",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", parents=[_common],
                   help="run the precheck and print status (no install)")
    sub.add_parser("install", parents=[_common],
                   help="run the precheck and install missing items")
    sub.add_parser("ensure-venv",
                   help="create the project venv if missing and print its python path")
    args = parser.parse_args(argv)

    if args.cmd == "ensure-venv":
        py = ensure_venv(force=False)
        if py:
            print(str(py))
            return 0
        if is_in_venv():
            print(f"already in venv: {sys.executable}", file=sys.stderr)
            return 0
        info = detect_platform()
        if in_throwaway_env(info):
            print(f"throwaway env ({info.short_label}); system python OK: {sys.executable}")
            return 0
        print("could not create venv; see errors above", file=sys.stderr)
        return 1

    if args.cmd == "check":
        result = run_precheck(
            interactive=False,
            auto_install_python=False,
            auto_install_tools=False,
        )
    else:  # install
        result = run_precheck(
            interactive=sys.stdin.isatty(),
            auto_install_python=args.auto_install_python,
            auto_install_tools=args.auto_install_prereqs,
            only=args.only.split(",") if args.only else None,
            dry_run=args.dry_run,
        )

    if args.json:
        print(result_to_json(result))
    else:
        _print_table(result)
    return 0 if result.ready else 1


if __name__ == "__main__":
    sys.exit(_module_main())

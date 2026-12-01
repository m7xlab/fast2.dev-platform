"""f2dev command: subcommands on top of the installer wizard (platform/cli.py).

The installer reads and writes files relative to its own folder, so it runs
from a workspace: a repository checkout when you are inside one, otherwise
~/.f2dev (or $F2DEV_HOME), refreshed from the files shipped in this package.
"""
from __future__ import annotations

import filecmp
import os
import shutil
import subprocess
import sys
from importlib import metadata, resources
from pathlib import Path

PROG = "f2dev"
MARKER = ".f2dev-version"

COMMANDS: dict[str, tuple[list[str], str]] = {
    "install": ([], "Run the deployment wizard (new environment, or continue one)"),
    "upgrade": (["--upgrade"], "Redeploy services at this version (add --services a,b for only some)"),
    "generate": (["--generate-only"], "Write every deployment file without deploying anything"),
    "check": (["--check"], "Health report: services, certificates, HTTPS endpoints"),
    "config": (["--show-config"], "Show the saved deployment configuration"),
    "restore": (["--from-repo"], "Restore deployment files from the encrypted repository: f2dev restore <git-url>"),
    "reset": (["--reset-services"], "Remove everything phases 2-6 installed; keep infrastructure and answers"),
    "destroy": (["--destroy"], "Destroy the environment (add --all to restore from the repository first)"),
    "cleanup": (["--cleanup"], "Delete local state files and logs"),
    "keycloak": (["--keycloak-help"], "Show the Keycloak admin login and setup help"),
    "doctor": (["--show-prereq-status"], "Check the tools this machine needs (terraform, helm, kubectl, cloud CLIs)"),
}


def version() -> str:
    try:
        return metadata.version("fast2dev")
    except metadata.PackageNotFoundError:
        return "dev"


def _checkout(start: Path) -> Path | None:
    for d in (start, *start.parents):
        if (d / "platform" / "cli.py").is_file() and (d / "terraform-modules").is_dir():
            return d
    return None


def _bundle() -> Path | None:
    try:
        b = Path(str(resources.files("f2dev") / "_bundle"))
    except (ModuleNotFoundError, TypeError):
        return None
    return b if (b / "platform" / "cli.py").is_file() else None


def sync_workspace(bundle: Path, home: Path, ver: str, force: bool = False) -> int:
    """Copy shipped files into the workspace. Never deletes; generated files are not shipped."""
    marker = home / MARKER
    if not force and marker.is_file() and marker.read_text().strip() == ver:
        return 0
    changed = 0
    for src in bundle.rglob("*"):
        if not src.is_file():
            continue
        dst = home / src.relative_to(bundle)
        if dst.is_file() and filecmp.cmp(src, dst, shallow=False):
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        changed += 1
    marker.write_text(ver + "\n")
    return changed


def workspace(force_sync: bool = False) -> Path:
    """Return the folder that holds platform/ and terraform-modules/."""
    if not os.environ.get("F2DEV_HOME"):
        repo = _checkout(Path.cwd())
        if repo:
            return repo
    home = Path(os.environ.get("F2DEV_HOME", Path.home() / ".f2dev")).expanduser()
    bundle = _bundle()
    if bundle is None:
        repo = _checkout(Path(__file__).resolve().parent)
        if repo:
            return repo
        sys.exit(f"{PROG}: installer files not found in this package; reinstall fast2dev")
    home.mkdir(parents=True, exist_ok=True)
    ver = version()
    n = sync_workspace(bundle, home, ver, force=force_sync)
    if n:
        print(f"[{PROG}] workspace {home} updated to {ver} ({n} files)", file=sys.stderr)
    return home


def usage() -> str:
    width = max(len(c) for c in [*COMMANDS, "workspace"])
    lines = [
        f"usage: {PROG} <command> [options]",
        "",
        "fast2.dev installer. Commands:",
        "",
        *(f"  {c.ljust(width)}  {h}" for c, (_, h) in COMMANDS.items()),
        f"  {'workspace'.ljust(width)}  Print the workspace folder (add --sync to refresh it)",
        "",
        "Options for install, upgrade and generate (see `f2dev install --help` for all):",
        "  -c, --config FILE      answers file      --non-interactive   no questions",
        "  --phase N              one phase (1-6)   --services a,b      only these services",
        "  --environment E        production | development",
        "",
        "Workspace: a repository checkout when run inside one, otherwise ~/.f2dev",
        "($F2DEV_HOME). Docs: https://fast2.dev/docs/",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print(usage())
        return 0
    if args[0] in ("-V", "--version", "version"):
        print(f"{PROG} {version()}")
        return 0

    cmd, rest = args[0], args[1:]
    if cmd == "workspace":
        print(workspace(force_sync="--sync" in rest))
        return 0
    if cmd not in COMMANDS:
        print(f"{PROG}: unknown command '{cmd}'\n\n{usage()}", file=sys.stderr)
        return 2

    flags = list(COMMANDS[cmd][0])
    if cmd == "restore":
        if not rest or rest[0].startswith("-"):
            print(f"usage: {PROG} restore <git-url> [--key-file FILE]", file=sys.stderr)
            return 2
        flags.append(rest.pop(0))

    root = workspace()
    platform_dir = root / "platform"
    env = dict(os.environ, F2DEV_PROG=PROG, F2DEV_COMMAND=cmd)
    try:
        return subprocess.call([sys.executable, str(platform_dir / "cli.py"), *flags, *rest], cwd=platform_dir, env=env)
    except KeyboardInterrupt:
        print(f"\nInterrupted. Run `{PROG} {cmd}` to continue.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())

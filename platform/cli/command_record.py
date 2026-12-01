"""Record the helm and kubectl commands a deployment runs, for the deployment repository README.

Phases 4 and 5 run every deployer under ``CommandRecorder``. Each ``helm upgrade`` and
``kubectl apply -f`` that starts is saved to ``cli/state/deploy_commands.json`` (the latest
command per release or manifest wins, the first deploy order is kept). Phase 6 writes them into
the README of the deployment repository, so its manual commands are the commands that ran.

Values that look secret are replaced before anything is written and the kubeconfig path is
replaced with ``kubeconfig.yaml``.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from pathlib import Path
from typing import Iterable

RECORD_FILE = Path("cli/state/deploy_commands.json")
SECRET_KEY = re.compile(r"(pass(word)?|secret|token|key|credential|private|auth)", re.IGNORECASE)
_LOCK = threading.Lock()


def _args(cmd) -> list[str] | None:
    if isinstance(cmd, (list, tuple)):
        return [str(a) for a in cmd]
    if isinstance(cmd, str):
        return cmd.split()
    return None


def _kind(args: list[str]) -> str | None:
    if not args:
        return None
    tool = os.path.basename(args[0])
    if tool == "helm" and len(args) > 2 and args[1] in ("upgrade", "install"):
        return "helm"
    if tool == "kubectl" and "apply" in args and ("-f" in args or "--filename" in args):
        flag = "-f" if "-f" in args else "--filename"
        manifest = args[args.index(flag) + 1] if args.index(flag) + 1 < len(args) else ""
        return "kubectl" if manifest and not os.path.isabs(manifest) else None
    return None


def sanitize(args: list[str]) -> list[str]:
    """Drop the local kubeconfig path and hide values that look like secrets."""
    out: list[str] = []
    skip_next = False
    for i, arg in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if arg == "--kubeconfig":
            out += ["--kubeconfig", "kubeconfig.yaml"]
            skip_next = True
            continue
        if arg.startswith("--kubeconfig="):
            out.append("--kubeconfig=kubeconfig.yaml")
            continue
        previous = args[i - 1] if i else ""
        if previous in ("--set", "--set-string", "--set-file") and "=" in arg:
            key, value = arg.split("=", 1)
            out.append(f"{key}=<from-vault>" if SECRET_KEY.search(key) else f"{key}={value}")
            continue
        if arg.startswith("--from-literal="):
            out.append(arg.split("=", 2)[0] + "=" + arg.split("=", 2)[1] + "=<redacted>")
            continue
        out.append(arg)
    return out


def _identity(kind: str, args: list[str]) -> str:
    namespace = ""
    for flag in ("--namespace", "-n"):
        if flag in args and args.index(flag) + 1 < len(args):
            namespace = args[args.index(flag) + 1]
    if kind == "helm":
        return f"helm:{namespace}/{args[2] if len(args) > 2 and not args[2].startswith('-') else args[3]}"
    flag = "-f" if "-f" in args else "--filename"
    return f"kubectl:{namespace}/{args[args.index(flag) + 1]}"


def load(path: Path | None = None) -> dict:
    path = path or RECORD_FILE
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {"commands": {}}


def record(cmd, path: Path | None = None) -> None:
    path = path or RECORD_FILE
    args = _args(cmd)
    kind = _kind(args or [])
    if not kind:
        return
    clean = sanitize(args)
    with _LOCK:
        data = load(path)
        commands = data.setdefault("commands", {})
        key = _identity(kind, clean)
        order = commands.get(key, {}).get("order", len(commands))
        commands[key] = {"order": order, "kind": kind, "args": clean}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2))


def ordered(path: Path | None = None) -> list[dict]:
    return sorted(load(path).get("commands", {}).values(), key=lambda c: c["order"])


class CommandRecorder:
    """Record matching commands started through ``subprocess`` while active."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self._original = None

    def __enter__(self):
        original = subprocess.Popen.__init__
        recorder_path = self.path

        def init(popen, args, *a, **kw):
            try:
                record(args, recorder_path)
            except Exception:  # noqa: BLE001 - recording must never break a deployment
                pass
            return original(popen, args, *a, **kw)

        self._original = original
        subprocess.Popen.__init__ = init
        return self

    def __exit__(self, *exc):
        if self._original is not None:
            subprocess.Popen.__init__ = self._original
        return False


def values_files(args: Iterable[str]) -> list[str]:
    args = list(args)
    return [args[i + 1] for i, a in enumerate(args) if a in ("--values", "-f") and i + 1 < len(args)]

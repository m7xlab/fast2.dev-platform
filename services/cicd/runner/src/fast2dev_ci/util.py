"""Logging, subprocess and small value helpers shared by every command."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Iterable, Mapping, Sequence

OUTPUT_DIR = Path(os.environ.get("F2D_OUTPUT_DIR", "/tmp/outputs"))

# Strip credentials and git userinfo from anything we print.
_SECRET_PATTERN = re.compile(r"(https?://)([^/@\s]+@)")


class CIError(RuntimeError):
    """A step failure with a human readable reason (no traceback in the log)."""


def redact(text: str) -> str:
    return _SECRET_PATTERN.sub(r"\1", text)


def _emit(icon: str, msg: str, *, err: bool = False) -> None:
    stream = sys.stderr if err else sys.stdout
    print(f"{icon}  {redact(msg)}", file=stream, flush=True)


def section(title: str) -> None:
    print(f"\n━━ {title}", flush=True)


def info(msg: str) -> None:
    _emit("→", msg)


def ok(msg: str) -> None:
    _emit("✅", msg)


def warn(msg: str) -> None:
    _emit("⚠️", msg)


def error(msg: str) -> None:
    _emit("❌", msg, err=True)


def skip(msg: str) -> None:
    _emit("⏭️", msg)


def bullet(msg: str) -> None:
    _emit("•", msg)


def _display_cmd(cmd: Sequence[str]) -> str:
    parts: list[str] = []
    for raw in cmd:
        text = str(raw)
        if text.startswith("http://") or text.startswith("https://"):
            # Keep host/path, drop userinfo already handled by redact.
            parts.append(text)
        else:
            parts.append(text)
    return redact(shlex.join(parts))


def print_table(headers: Sequence[str], rows: Sequence[Sequence[object]], *, indent: str = "   ") -> None:
    """Aligned columns so Argo logs read as a small table."""
    cols = [str(h) for h in headers]
    data = [[redact(str(cell)) for cell in row] for row in rows]
    widths = [len(h) for h in cols]
    for row in data:
        for i, cell in enumerate(row):
            if i < len(widths):
                widths[i] = max(widths[i], len(cell))

    def _line(cells: Sequence[str]) -> str:
        return indent + "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(cells))

    print(_line(cols), flush=True)
    print(indent + "  ".join("-" * w for w in widths), flush=True)
    for row in data:
        print(_line(row), flush=True)


def run(
    cmd: Sequence[str],
    *,
    cwd: str | os.PathLike | None = None,
    env: Mapping[str, str] | None = None,
    check: bool = True,
    capture: bool = False,
    quiet: bool = False,
    label: str | None = None,
    echo_on_fail: bool = True,
    separate_stderr: bool = False,
) -> subprocess.CompletedProcess:
    """Run a command. ``quiet`` hides stdout unless the command fails and ``echo_on_fail``."""
    pretty = label or _display_cmd(cmd)
    info(pretty)
    merged = {**os.environ, **(env or {})}
    hide = capture or quiet
    if hide:
        err = subprocess.PIPE if separate_stderr else subprocess.STDOUT
        out = subprocess.PIPE
    else:
        err = None
        out = None
    proc = subprocess.run(
        [str(c) for c in cmd],
        cwd=str(cwd) if cwd else None,
        env=merged,
        text=True,
        stdout=out,
        stderr=err,
    )
    if proc.returncode != 0:
        if hide and echo_on_fail and proc.stdout:
            print(redact(proc.stdout), flush=True)
        if check:
            raise CIError(f"{pretty} failed (exit {proc.returncode})")
        warn(f"{pretty} exited {proc.returncode}")
        return proc
    if quiet:
        ok(pretty)
    return proc


def as_bool(value: object, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "yes", "y", "on"}


def slugify(value: str) -> str:
    """Branch name → identifier usable in DAG ids, variable keys and paths."""
    return re.sub(r"[^a-zA-Z0-9_]", "_", value)


def unique(items: Iterable[str]) -> list[str]:
    seen: dict[str, None] = {}
    for item in items:
        seen.setdefault(item, None)
    return list(seen)


def write_output(name: str, value: object) -> None:
    """Write an Argo output parameter (``valueFrom.path: /tmp/outputs/<name>``)."""
    out_dir = Path(os.environ.get("F2D_OUTPUT_DIR", OUTPUT_DIR))
    out_dir.mkdir(parents=True, exist_ok=True)
    text = value if isinstance(value, str) else json.dumps(value)
    (out_dir / name).write_text(text)


def require_env(*names: str) -> dict[str, str]:
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        raise CIError("missing required environment variables: " + ", ".join(missing))
    return {n: os.environ[n] for n in names}


def tooling_banner() -> None:
    """One-line versions so a log immediately shows which dbt/dbtf ran."""
    bits: list[str] = []
    for exe, flag in (("dbt", "--version"), ("dbtf", "--version"), ("dbt-bouncer", "--version")):
        try:
            proc = subprocess.run([exe, flag], text=True, capture_output=True, timeout=20)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue
        line = (proc.stdout or proc.stderr or "").strip().splitlines()
        if not line:
            continue
        bits.append(line[0].replace("Core:", "dbt").strip())
    if bits:
        info("tooling  " + "  ·  ".join(bits))

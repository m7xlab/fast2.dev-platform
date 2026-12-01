"""Logging, subprocess and small value helpers shared by every command."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Mapping, Sequence

_SECRET_PATTERN = re.compile(r"(https?://)([^/@\s]+@)")
JINJA_PATTERN = re.compile(r"\{\{[^}]*\}\}")


class BIError(RuntimeError):
    """A step failure with a human readable reason (no traceback in the log)."""


def redact(text: str) -> str:
    return _SECRET_PATTERN.sub(r"\1", text)


def section(title: str) -> None:
    print(f"\n━━ {title}", flush=True)


def info(msg: str) -> None:
    print(f"→  {redact(msg)}", flush=True)


def ok(msg: str) -> None:
    print(f"✅  {redact(msg)}", flush=True)


def warn(msg: str) -> None:
    print(f"⚠️  {redact(msg)}", flush=True)


def error(msg: str) -> None:
    print(f"❌  {redact(msg)}", file=sys.stderr, flush=True)


def run(
    cmd: Sequence[str],
    *,
    cwd: str | os.PathLike | None = None,
    env: Mapping[str, str] | None = None,
    check: bool = True,
    capture: bool = False,
    input_text: str | None = None,
) -> subprocess.CompletedProcess:
    """Run a command, streaming output unless ``capture`` is set."""
    info("$ " + " ".join(shlex.quote(str(c)) for c in cmd))
    merged = {**os.environ, **(env or {})}
    proc = subprocess.run(
        [str(c) for c in cmd],
        cwd=str(cwd) if cwd else None,
        env=merged,
        text=True,
        input=input_text,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.STDOUT if capture else None,
    )
    if check and proc.returncode != 0:
        if capture and proc.stdout:
            print(redact(proc.stdout), flush=True)
        raise BIError(f"command failed ({proc.returncode}): {cmd[0]} {cmd[1] if len(cmd) > 1 else ''}")
    return proc


def as_bool(value: object, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "yes", "y", "on"}


def is_falsey(value: object) -> bool:
    """Empty or explicit false — used for DATA_ANALYSIS_PROJECT skip."""
    if value is None:
        return True
    text = str(value).strip()
    return text == "" or text.lower() in {"false", "0", "no", "n", "off"}


def slugify(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]", "_", value)


def require_env(*names: str) -> dict[str, str]:
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        raise BIError("missing required environment variables: " + ", ".join(missing))
    return {n: os.environ[n] for n in names}


def decode_secret(value: str) -> bytes:
    """Accept base64 or raw bytes (service-account JSON, keys)."""
    import base64

    try:
        return base64.b64decode(value, validate=True)
    except Exception:
        return value.encode()


def decode_json_secret(value: str) -> dict:
    raw = decode_secret(value)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BIError(f"secret is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise BIError("secret JSON must be an object")
    return data


def strip_jinja(text: str) -> str:
    return JINJA_PATTERN.sub("", text)

"""Logging and small helpers."""
from __future__ import annotations

import os
import re
import sys


class InitError(RuntimeError):
    """A step failure with a human readable reason."""


def info(msg: str) -> None:
    print(f"[f2d-ld-init] {msg}", flush=True)


def error(msg: str) -> None:
    print(f"[f2d-ld-init] ERROR: {msg}", file=sys.stderr, flush=True)


def require_env(*names: str) -> dict[str, str]:
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        raise InitError("missing required environment variables: " + ", ".join(missing))
    return {n: os.environ[n] for n in names}


_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def assert_sha256_hex(value: str) -> str:
    digest = value.lower()
    if not _HEX64.fullmatch(digest):
        raise InitError("token hash is not a 64-char sha256 hex digest")
    return digest

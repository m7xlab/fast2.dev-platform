"""Path helpers that keep request-supplied names inside a fixed root directory."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-.]{0,254}$")


class UnsafePathError(ValueError):
    """A name or path would leave its root directory."""


def safe_name(name: str) -> str:
    if not SAFE_NAME.match(name or "") or ".." in name:
        raise UnsafePathError(f"invalid name {name!r}")
    return name


def safe_join(root: Path | str, *parts: str) -> Path:
    base = os.path.realpath(str(root))
    candidate = os.path.realpath(os.path.join(base, *parts))
    if candidate != base and not candidate.startswith(base + os.sep):
        raise UnsafePathError("path escapes its root directory")
    return Path(candidate)


def safe_join_or_none(root: Path | str, *parts: str) -> Optional[Path]:
    try:
        return safe_join(root, *parts)
    except (UnsafePathError, OSError):
        return None

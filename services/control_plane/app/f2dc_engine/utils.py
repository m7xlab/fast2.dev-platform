"""Small helpers shared by the f2dc engine."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

#: Engine version reported in the data-dict metadata and the CLI.
F2DC_VERSION = "1.1.0"

#: Upstream releases this engine and the vendored viewer bundle are in sync with
#: (datnguye/dbt-docs and datnguye/dbterd). Compare against these when updating.
UPSTREAM_DBDOCS_VERSION = "1.9.0"
UPSTREAM_DBTERD_VERSION = "1.38.0"

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def safe_filename(name: str) -> str:
    """Sanitize *name* into a filesystem-safe filename stem."""
    cleaned = _SAFE_NAME_RE.sub("_", str(name)).strip("._") or "node"
    return cleaned


def resolve_target_dir(project_dir: Path) -> Path:
    """Accept either the project root (uses ``target/``) or the target dir itself."""
    if (project_dir / "manifest.json").is_file():
        return project_dir
    return project_dir / "target"


def json_bytes(value: Any) -> bytes:
    """Deterministic compact JSON bytes (the engine's one serializer)."""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")


def normalize_f2dc_json_export(path: "str | Path") -> None:
    """Lowercase every top-level key of a JSON artefact in place.

    Mirrors ``normalize_f2dq_json_export`` (``app/f2dq_engine/utils.py``) for
    the auxiliary JSON exports. NOTE the main data payload
    (``f2dc-data.json``) keeps the upstream camelCase contract
    (``columnLineage``, ``byDatabase``) and is NOT passed through this.
    """
    p = Path(path)
    with p.open("r", encoding="utf-8") as f:
        data = json.load(f)

    if isinstance(data, list):
        normalized: Any = [
            {str(k).lower(): v for k, v in row.items()} if isinstance(row, dict) else row
            for row in data
        ]
    elif isinstance(data, dict):
        normalized = {str(k).lower(): v for k, v in data.items()}
    else:
        return

    with p.open("w", encoding="utf-8") as f:
        json.dump(normalized, f, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

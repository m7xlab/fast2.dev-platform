"""``python -m app.dbt_engine compile --project <name>`` CLI.

Mirrors the CLI shape of ``app.f2dq_engine`` (``python -m app.f2dq_engine
generate --project-dir ...``) so an operator can trigger a compile
from inside the running pod without going through the HTTP path. Used
by smoke tests and the local dev / CI sanity loops.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional, Sequence

# Import the function directly; ``from . import compile as _compile``
# would shadow it with itself (``app.dbt_engine.compile`` is the
# function re-exported from ``app.dbt_engine.compile.compile``, so
# ``_compile.compile(...)`` would be ``<func>.compile(...)`` →
# ``AttributeError: 'function' object has no attribute 'compile'``).
from .compile import compile as _compile_fn


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m app.dbt_engine",
        description="fast2dev single-project dbt compile.",
    )
    p.add_argument(
        "command",
        choices=("compile",),
        help="Only ``compile`` is supported for now.",
    )
    p.add_argument(
        "--project", required=True,
        help="dbt project directory name under $F2DC_PROJECTS_ROOT.",
    )
    p.add_argument(
        "--project-dir",
        help="Override the project root path (used by tests).",
    )
    p.add_argument(
        "--skip-deps",
        action="store_true",
        help="Skip the ``dbt deps`` stage (assume already installed).",
    )
    p.add_argument(
        "--timeout", type=int, default=1800,
        help="Per-subprocess timeout, in seconds (default 1800).",
    )
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "compile":
        project_root = Path(args.project_dir) if args.project_dir else None
        result = _compile_fn(
            args.project,
            project_root=project_root,
            skip_deps=bool(args.skip_deps),
            timeout_seconds=int(args.timeout),
        )
        json.dump(result.to_dict(), sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0 if result.ok else 1
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
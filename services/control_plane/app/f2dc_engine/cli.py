"""``python -m app.f2dc_engine generate`` — local-first CLI for the engine.

From any workstation with the CP source tree checked out::

    python -m app.f2dc_engine generate \\
        --project-dir /data/projects/carbid_faker_sales \\
        --out-dir /data/reports/carbid_faker_sales/f2dc

Writes ``f2dc-data.json``, ``f2dc-data.json.gz`` and the ``api/v1/`` REST
tree into ``--out-dir``. No FastAPI app, no dbt invocation.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from . import generate as generate_mod


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="app.f2dc_engine",
        description="fast2.dev Data Catalog — dbdocs-derived catalog generator",
    )
    parser.add_argument("--log-level", default="INFO")
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("generate", help="Build the f2dc payload + REST tree for one dbt project")
    gen.add_argument(
        "--project-dir",
        type=Path,
        required=True,
        help="Path to the dbt project (with dbt_project.yml + target/manifest.json)",
    )
    gen.add_argument(
        "--out-dir",
        type=Path,
        required=True,
        help="Output directory (e.g. /data/reports/<project>/f2dc); re-created on each run",
    )
    gen.add_argument("--project-name", default=None, help="Display name (default: dir name)")

    return parser


def main(argv: "list[str] | None" = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    _log = logging.getLogger("app.f2dc_engine")

    if args.command == "generate":
        result = generate_mod.generate(
            project_dir=args.project_dir,
            out_dir=args.out_dir,
            project_name=args.project_name,
        )
        print(json.dumps(result.to_dict(), indent=2, default=str))
        return 0 if result.ok else 2
    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    sys.exit(main())

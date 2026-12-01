"""``python -m app.f2dq_engine generate`` — local-first CLI for the engine.

This is the local-first path: from any workstation with the CP
source tree checked out, an operator can run::

    python -m app.f2dq_engine generate \
        --project-dir /data/projects/carbid_faker_sales \
        --reports-dir /tmp/f2dq_demo/carbid_faker_sales

…without spinning up the FastAPI app or the Kubernetes pod. The
resulting ``reports-dir`` is a self-contained directory of JSON files
the static-site renderer (``f2dq_site``) and the FastAPI router both
read.

Telemetry off by construction — no dbt invocation, no analytics SDK.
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
        prog="app.f2dq_engine",
        description="fast2.dev Data Quality — f2dq engine",
    )
    parser.add_argument("--log-level", default="INFO")
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser(
        "generate",
        help="Build all f2dq JSON artefacts for one dbt project",
    )
    gen.add_argument(
        "--project-dir",
        type=Path,
        required=True,
        help="Path to the dbt project (with dbt_project.yml + target/manifest.json)",
    )
    gen.add_argument(
        "--reports-dir",
        type=Path,
        required=True,
        help="Output directory; artefacts are written under <reports-dir>/<project-name>/",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    _log = logging.getLogger("app.f2dq_engine")

    if args.command == "generate":
        result = generate_mod.generate(
            project_dir=args.project_dir,
            reports_dir=args.reports_dir,
        )
        print(json.dumps({
            "ok": result.ok,
            "project": result.project,
            "project_dir": str(result.project_dir),
            "reports_dir": str(result.reports_dir),
            "manifest_error": result.manifest_error,
            "files": sorted(result.written.keys()),
            "duration_seconds": result.duration_seconds,
            "error": result.error,
        }, indent=2))
        return 0 if result.ok else 2
    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
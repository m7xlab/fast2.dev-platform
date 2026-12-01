"""Entrypoint for ``python -m app.dbt_engine``.

Delegates to :mod:`app.dbt_engine.cli` so the same parser is reachable
both as ``python -m app.dbt_engine compile --project <name>`` and as
``python -m app.dbt_engine.cli compile --project <name>``.
"""
from __future__ import annotations

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
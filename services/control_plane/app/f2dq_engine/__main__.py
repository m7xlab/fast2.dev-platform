"""``python -m app.f2dq_engine ...`` entry point.

Delegates to :mod:`app.f2dq_engine.cli`.
"""
from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
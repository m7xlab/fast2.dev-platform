"""
``python -m cli`` entrypoint.

Equivalent to running ``python cli.py`` from the parent directory,
but uses the package layout. The full host precheck + Click command
lives in :func:`cli.main.main`.
"""

from __future__ import annotations

import sys

from .main import main


if __name__ == "__main__":
    sys.exit(main())

"""f2dc_engine — the fast2.dev Data Catalog generator.

Reverse-engineered from the upstream ``dbdocs`` pipeline (MIT, datnguye/
dbt-docs) into the control plane, mirroring ``app/f2dq_engine``.

Public entry points:

* :func:`app.f2dc_engine.generate.build_data` — the ONE data dict.
* :func:`app.f2dc_engine.generate.generate` — payload + ``api/v1/`` tree.
* :func:`app.f2dc_engine.cli.main` — ``python -m app.f2dc_engine generate``.
"""

from .utils import F2DC_VERSION

__all__ = ["F2DC_VERSION"]

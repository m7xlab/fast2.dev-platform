"""F2DC (fast2.dev Data Catalog) services package.

We fork the upstream ``dbdocs`` Python CLI (MIT-licensed, repo at
``services/governance/dbt-docs``) and re-name the fork ``f2dc`` (fast2.dev
Catalog). The dbt-docs repo itself is NOT modified — we just ``pip install``
the published ``dbdocs`` package, run its ``dbdocs generate`` CLI in a
subprocess, and serve the resulting ``target/site/`` artefacts through the
new ``/api/f2dc/*`` FastAPI surface.

The package provides the backend: a runner that produces
``target/manifest.json`` + ``target/catalog.json`` via ``dbt`` and then
``target/site/`` via ``dbdocs generate``; a registry that walks
``/data/projects/`` on boot; an APScheduler cron runner mirroring the
f2dq pattern; and a set of REST endpoints. The upstream React Flow SPA is
mounted as an iframe.

Submodules:
  * ``registry``   — scans ``/data/projects/`` + ``target/site/`` and keeps
                     the DB in sync (model_count, column_count, has_erd,
                     last_built_at, last_built_size_bytes).
  * ``runner``     — runs ``dbt deps`` + ``dbt docs generate`` +
                     ``dbdocs generate`` for a single project, writes the
                     site to ``<project>/target/site/``.
  * ``scheduler``  — installs an APScheduler cron job per enabled project.

Routing:
  The HTTP surface lives in ``app/routers/f2dc.py``. The legacy
  ``/api/catalog/*`` prefix keeps its existing endpoints (used by the old
  ``DataCatalog.tsx`` SPA route) — those are unchanged and outside the
  scope of this package.
"""
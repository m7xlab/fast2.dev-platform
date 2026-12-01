"""Single per-project dbt compile engine.

Replaces the implicit multi-shard-of-dbt pattern where:

  * the catalog runner ran ``dbt deps`` + ``dbt docs generate`` +
    ``dbdocs generate`` (f2dc)
  * the quality runner read ``target/manifest.json`` directly (f2dq,
    no subprocess)
  * the legacy ``dbt_cli.run_dbt_docs_generate`` had its own
    ``dbt deps`` + ``dbt docs generate`` invocation (unused but
    reference copy)
  * the CI sync ran ``dbt deps`` + ``dbt docs generate`` via the
    local fast2dev-ci CLI on the actions runner

Each of those paths re-invoked ``dbt`` independently. This
module centralises the compile step in **one** action:

    POST /api/dbt/projects/{name}/compile

The action runs ``dbt deps`` + ``dbt parse`` once per project, captures
every artefact dbt emits (``manifest.json``, ``run_results.json``,
``sources.json``, optional ``catalog.json``) into the canonical
``<projects_root>/<project>/target/`` directory, and bumps the cache
version on every dependent layer so the next reads populate the cache
from a single source of truth.

Why ``dbt parse`` and not ``dbt docs generate``?
-------------------------------------------------
``dbt parse`` is the offline equivalent of ``dbt docs generate``: it
runs the parser + jinja compilation + manifest serialisation but **does
not** connect to a warehouse. The CP pod doesn't have a BigQuery SA
mounted for itself, so ``dbt docs generate`` (and ``dbt run``) are
not viable here. ``dbt parse`` gives us:

  * ``target/manifest.json`` (input for f2dq + f2dc model browser)
  * ``target/run_results.json`` (input for tests_history / dashboard)
  * ``target/sources.json`` (input for source health)

This is the same contract the legacy CI runner produces at the e2e
step (we mirror its artefact set so the data-control-plane layers
keep their shape).

When ``profile_dir`` is reachable + a BQ SA is mounted (e.g. the
actions-runner CI path or a future sibling Job pod), the compile also
emits ``target/catalog.json``. The CP pod skips the catalog.json
emission gracefully (catalog.json is best-effort; downstream code
already tolerates its absence).

Telemetry off by construction — no analytics SDK, no outbound HTTP.
"""
from __future__ import annotations

from .compile import (
    ArtefactSet,
    CompileResult,
    DbtStep,
    DbtStepResult,
    compile,
    run_dbt_steps,
    run_operation,
)

__all__ = [
    "compile",
    "CompileResult",
    "ArtefactSet",
    "DbtStep",
    "DbtStepResult",
    "run_dbt_steps",
    "run_operation",
]
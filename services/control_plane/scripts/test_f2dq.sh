#!/bin/bash
# F9 — fast2.dev f2dq test runner.
#
# Runs every f2dq-related test in the repo in one shot. The CI
# pipeline calls this script as part of the e2e suite; devs run it
# locally before opening a PR.
#
# What it covers (Lap 30):
#   * the dbt-side package parse (via pytest's dbt test)
#   * the JSON contract (test_f2dq_json_contract.py)
#   * the panels renderer (test_f2dq_panels.py)
#   * the cache (test_f2dq_cache.py)
#   * the dbt pipeline orchestrator (test_f2dq_dbt_pipeline.py)
#   * the 20-theme snapshot (test_f2dq_theme_snapshot.py)
#   * the perf budget (test_f2dq_perf_budget.py)
#   * the dbt project summary (test_dbt_project_summary.py)
#
# Excludes test_sites_built.py (which needs the demo module that
# lives outside the test scope of this lap).
#
# Usage:
#   ./scripts/test_f2dq.sh
#
# Env overrides:
#   PYTEST       default: pytest
#   PYTEST_ARGS  default: -q
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}/.."

PYTEST="${PYTEST:-pytest}"
PYTEST_ARGS="${PYTEST_ARGS:--q}"

echo ">>> f2dq test suite (Lap 30)"
echo ""

# 1. Frontend typecheck (catches TS regressions in the SPA)
echo ">>> 1/2 frontend typecheck"
(
    cd frontend
    npx tsc --noEmit
) || {
    echo "frontend typecheck failed" >&2
    exit 1
}
echo ""

# 2. Backend pytest
echo ">>> 2/2 backend pytest"
${PYTEST} ${PYTEST_ARGS} \
    tests/test_f2dq_panels.py \
    tests/test_f2dq_cache.py \
    tests/test_f2dq_json_contract.py \
    tests/test_f2dq_dbt_pipeline.py \
    tests/test_f2dq_theme_snapshot.py \
    tests/test_f2dq_perf_budget.py \
    tests/test_dbt_project_summary.py

echo ""
echo ">>> f2dq test suite: ok"

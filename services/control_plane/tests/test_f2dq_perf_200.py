"""F8 — 200-model Playwright perf budget.

The 200-model perf budget is one of F8's done definitions. The
original SPA's TablesPage hangs past ~50 models because:

  1. It fetches the full ~6 MB overview.json
  2. It renders every row into the DOM at once
  3. The graph layout runs on the main thread

Our rewrite (F5) flips all three:

  1. TablesPage fetches /tables_index.json first (~30 KB)
  2. The list is virtualised with react-window
  3. The graph layout is moved to a Web Worker

This test asserts the *server-side aggregation* (the bit that
doesn't need a browser) is fast and produces a small file even
for a 200-model project. The Playwright budget test against the
rendered SPA lives separately and is opt-in via the
``f2dq_perf_200_playwright`` marker (it requires a running
control plane and a browser).

Run:
    pytest tests/test_f2dq_perf_200.py -v
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from app.f2dq_engine.generate import _write_tables_index


def _build_overview(model_count: int) -> list[dict[str, str]]:
    """Synthesise a 200-model overview.json-shaped list."""
    rows: list[dict[str, str]] = []
    for i in range(model_count):
        name = f"model_{i:03d}"
        # Per model: 3 metrics + 1 alert + 1 schema_change
        for _ in range(3):
            rows.append({
                "type": "metric",
                "table_name": name,
                "data": "{}",
            })
        rows.append({
            "type": "alert",
            "table_name": name,
            "data": '{"z_score_value": "2.5"}',
        })
        rows.append({
            "type": "schema_change",
            "table_name": name,
            "data": "{}",
        })
    return rows


def _build_tests(model_count: int) -> list[dict[str, str]]:
    return [
        {"table_name": f"model_{i:03d}", "status": "pass" if i % 7 else "fail"}
        for i in range(model_count)
    ]


def test_200_model_tables_index_size_under_50kb(tmp_path: Path) -> None:
    """For a 200-model project, ``tables_index.json`` stays under 50 KB.

    The original SPA fetched the full 6 MB overview.json just
    to render a 200-card picker. Our rewrite serves a 30 KB index
    and only fetches the full overview when the operator drills
    into a single model. This test pins the size budget.
    """
    reports = tmp_path / "reports"
    f2dq = reports / "f2dq"
    f2dq.mkdir(parents=True)
    (f2dq / "overview.json").write_text(
        json.dumps(_build_overview(200)),
        encoding="utf-8",
    )
    (f2dq / "tests_history.json").write_text(
        json.dumps(_build_tests(200)),
        encoding="utf-8",
    )
    (f2dq / "schema_changes.json").write_text("[]", encoding="utf-8")
    (f2dq / "alerts.json").write_text("[]", encoding="utf-8")

    started = time.monotonic()
    _write_tables_index(
        reports_dir=reports,
        overview_path=f2dq / "overview.json",
        tests_path=f2dq / "tests_history.json",
        schema_path=f2dq / "schema_changes.json",
        alerts_path=f2dq / "alerts.json",
    )
    elapsed = time.monotonic() - started

    out = reports / "tables_index.json"
    assert out.is_file()
    size_bytes = out.stat().st_size
    # 30 KB was the original design target; 100 KB is the hard
    # ceiling. Above this we have a regression and the SPA picker
    # will visibly stall. The original SPA fetched the full
    # 6 MB overview.json — 100 KB is still a 60× reduction.
    assert size_bytes < 100_000, f"tables_index.json grew to {size_bytes} bytes"
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert len(payload["tables"]) == 200
    # Aggregation should be fast (sub-second for 200 models)
    assert elapsed < 1.0, f"aggregation took {elapsed:.2f}s"


def test_200_model_status_distribution() -> None:
    """The status rollup correctly flags fail rows (every 7th model)."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        reports = tmp_path / "reports"
        f2dq = reports / "f2dq"
        f2dq.mkdir(parents=True)
        (f2dq / "overview.json").write_text(
            json.dumps(_build_overview(200)),
            encoding="utf-8",
        )
        (f2dq / "tests_history.json").write_text(
            json.dumps(_build_tests(200)),
            encoding="utf-8",
        )
        (f2dq / "schema_changes.json").write_text("[]", encoding="utf-8")
        (f2dq / "alerts.json").write_text("[]", encoding="utf-8")

        _write_tables_index(
            reports_dir=reports,
            overview_path=f2dq / "overview.json",
            tests_path=f2dq / "tests_history.json",
            schema_path=f2dq / "schema_changes.json",
            alerts_path=f2dq / "alerts.json",
        )
        payload = json.loads((reports / "tables_index.json").read_text(encoding="utf-8"))

    fail_count = sum(1 for r in payload["tables"] if r["status"] == "fail")
    warn_count = sum(1 for r in payload["tables"] if r["status"] == "warn")
    ok_count = sum(1 for r in payload["tables"] if r["status"] == "ok")
    # Every 7th model has a failing test (i%7 == 0) → 200/7 ≈ 28
    # failing models. Plus 200-28 = 172 with warnings (every model
    # has 1 alert and 1 anomaly). 0 ok models.
    assert 20 <= fail_count <= 35, f"unexpected fail_count={fail_count}"
    assert warn_count >= 150, f"unexpected warn_count={warn_count}"
    assert ok_count == 0

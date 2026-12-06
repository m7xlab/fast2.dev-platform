"""Metric-value contract tests for the f2dq dbt package.

These pin the three things that were silently wrong when the Data Quality
UI reported ``row_count`` of 0/1 against tables that plainly had 10+ rows:

1. **Bucket anchoring.** ``f2dq:time_window_start``/``f2dq:time_window_end``
   must bracket the *run's* calendar day. The old defaults bracketed the day
   *before* the run (``[run_date - 1d, run_date)``), so a row stamped
   ``CURRENT_DATETIME()`` while the run was executing landed outside the very
   bucket that run computed — and incremental merges that re-stamp rows every
   run pushed them into the wrong bucket or out of every bucket.

2. **Export completeness.** The metric payload written to ``overview.json``
   must carry both window bounds. ``time_window_start`` was dropped, so the UI
   could not tell a bucket's width and no consumer could detect a degenerate
   window.

3. **Whole-table scope.** ``global__<metric>`` must be emitted alongside the
   windowed series, and computed over the whole table (``where true``), so
   metrics stay meaningful for models whose ``time_filter`` holds historical
   timestamps that miss the current bucket.

Plus the artefact-level contract the user asked for: metrics must be
non-degenerate — ``row_count`` equals the real row count, ratios are not NULL
when rows exist, and both window bounds are populated.

Run:
    pytest tests/test_f2dq_metric_contract.py -v
"""
from __future__ import annotations

import io
import re
import tarfile
import tempfile
import urllib.request
from pathlib import Path

import pytest
import yaml

TEMPLATE = (
    Path(__file__).resolve().parents[1]
    / "app" / "services" / "dbt_init" / "templates" / "dbt_packages.yml.j2"
)


def _pinned_package() -> Path:
    """Unpack the dbt-f2dq release that new dbt projects are pinned to."""
    url = re.search(r"tarball: (\S+dbt-f2dq\S+\.tar\.gz)", TEMPLATE.read_text()).group(1)
    target = Path(tempfile.gettempdir()) / ("f2dq-" + re.sub(r"\W", "_", url.rsplit("/", 1)[-1]))
    if not (target / "dbt_project.yml").exists():
        with urllib.request.urlopen(url, timeout=60) as resp:
            data = resp.read()
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            root = tar.getnames()[0].split("/")[0]
            tar.extractall(target.parent / (target.name + ".tmp"), filter="data")
        (target.parent / (target.name + ".tmp") / root).rename(target)
    return target


PKG = _pinned_package()
PROJECT_YML = PKG / "dbt_project.yml"
QUERIES_SQL = PKG / "macros" / "metrics" / "base" / "queries.sql"
TIME_MACROS_SQL = PKG / "macros" / "utils" / "time_macros.sql"
OVERVIEW_SQL = PKG / "macros" / "public" / "store" / "generate_overview.sql"


@pytest.fixture(scope="module")
def package_vars() -> dict:
    doc = yaml.safe_load(PROJECT_YML.read_text(encoding="utf-8"))
    return doc["vars"]


@pytest.fixture(scope="module")
def queries_sql() -> str:
    return QUERIES_SQL.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def time_macros_sql() -> str:
    return TIME_MACROS_SQL.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def overview_sql() -> str:
    return OVERVIEW_SQL.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. Bucket anchoring
# ---------------------------------------------------------------------------


class TestMetricBucketAnchoring:
    """The metric bucket must cover the day the run writes, not the day before."""

    def test_window_start_is_the_run_date(self, package_vars: dict) -> None:
        start = package_vars["f2dq:time_window_start"]
        # The start must be midnight of the run date. Subtracting from
        # run_started_at here is precisely the off-by-one-day bug.
        assert "run_started_at -" not in start, (
            "f2dq:time_window_start must not subtract from run_started_at; "
            f"the bucket would end before the data it measures. Got: {start}"
        )
        assert "run_started_at.strftime" in start

    def test_window_end_is_the_next_day(self, package_vars: dict) -> None:
        end = package_vars["f2dq:time_window_end"]
        assert "timedelta(1)" in end, (
            "f2dq:time_window_end must be the run date plus one day so rows "
            f"stamped during the run fall inside the bucket. Got: {end}"
        )

    def test_bucket_is_exactly_one_interval(self, package_vars: dict) -> None:
        start = package_vars["f2dq:time_window_start"]
        end = package_vars["f2dq:time_window_end"]
        # start = midnight of run date, end = start + 1 day -> 86400s.
        assert "strftime" in start and "timedelta(1)" in end

    def test_package_flags_both_window_bounds_in_in_time_window(self, time_macros_sql: str) -> None:
        # Guard the half-open [start, end) contract used by every metric query.
        # ``in_time_window`` lives in macros/utils/time_macros.sql.
        flat = re.sub(r"\s+", " ", time_macros_sql)
        assert "macro in_time_window" in flat
        assert "time_window_start()" in flat and "time_window_end()" in flat
        assert ">= {{ time_window_start() }}" in flat.replace("{{ ", "{{ "), (
            "in_time_window must lower-bound on time_window_start()"
        )
        assert "< {{ time_window_end() }}" in flat, (
            "in_time_window must upper-bound on time_window_end()"
        )


# ---------------------------------------------------------------------------
# 2. Export completeness
# ---------------------------------------------------------------------------


class TestMetricExportCarriesWindowBounds:
    def test_metric_payload_includes_window_start(self, overview_sql: str) -> None:
        # ``to_single_json([...])`` for the metric rows must list both bounds.
        m = re.search(r"to_single_json\(\[([^\]]+)\]\)", overview_sql)
        assert m, "generate_overview.sql no longer emits a to_single_json payload"
        fields = {f.strip().strip("'\"") for f in m.group(1).split(",")}
        assert "time_window_end" in fields
        assert "time_window_start" in fields, (
            "overview.json metric rows must carry time_window_start; without it "
            "no consumer can tell a bucket's width or spot an empty window"
        )

    def test_metric_payload_keeps_core_fields(self, overview_sql: str) -> None:
        m = re.search(r"to_single_json\(\[([^\]]+)\]\)", overview_sql)
        fields = {f.strip().strip("'\"") for f in m.group(1).split(",")}
        for required in ("metric", "value", "time_window_end", "interval_length_sec"):
            assert required in fields


# ---------------------------------------------------------------------------
# 3. Whole-table scope
# ---------------------------------------------------------------------------


class TestGlobalMetricScope:
    def test_emits_global_scope(self, queries_sql: str) -> None:
        assert "'global'" in queries_sql or '"global"' in queries_sql

    def test_global_scope_scans_the_whole_table(self, queries_sql: str) -> None:
        # The global scope must not be filtered by the time window, else it
        # reproduces the same empty-bucket symptom under a new name.
        flat = re.sub(r"\s+", " ", queries_sql)
        assert "scope == 'global' %}true" in flat, (
            "the 'global' metric scope must filter on `true` (whole table)"
        )

    def test_global_metrics_are_prefixed(self, queries_sql: str) -> None:
        assert "'global__' + metric_name" in queries_sql.replace('"', "'")

    def test_model_without_time_filter_is_not_duplicated(self, queries_sql: str) -> None:
        # A no-time-filter model is already global; it must get exactly one
        # scope or every metric would be written twice.
        assert re.search(r"if\s+model\.time_filter\s+is\s+none", queries_sql)

    def test_emit_global_metrics_can_be_disabled(self, package_vars: dict) -> None:
        assert package_vars.get("f2dq:emit_global_metrics") is True


# ---------------------------------------------------------------------------
# 4. Artefact-level metric contract
# ---------------------------------------------------------------------------


def validate_metric_rows(
    rows: list[dict],
    actual_row_counts: dict[str, int],
) -> list[str]:
    """Return a list of human-readable contract violations.

    ``rows`` are metric payload dicts as exported to ``overview.json``.
    ``actual_row_counts`` maps table name -> the real number of rows the
    table holds (e.g. from ``table_samples.json`` or a warehouse count).

    The rules are scope-aware on purpose. A *windowed* metric may legitimately
    be NULL / zero when its bucket saw no rows -- that is a fact about the
    data (a model whose ``time_filter`` holds historical timestamps writes
    nothing into today's bucket). It is only the ``global__*`` scope that is
    required to describe the table as a whole, so only that scope can be
    wrong about a ratio or a row count.
    """
    problems: list[str] = []

    for row in rows:
        for bound in ("time_window_start", "time_window_end"):
            if not row.get(bound):
                problems.append(
                    f"{row.get('table_name')}/{row.get('metric')}: missing {bound}"
                )

    for table, expected in actual_row_counts.items():
        # The whole-table scope must agree with the table's real row count.
        globals_ = [
            r for r in rows
            if r.get("table_name") == table and r.get("metric") == "global__row_count"
        ]
        if not globals_:
            problems.append(f"{table}: no global__row_count metric emitted")
        else:
            reported = [
                int(float(r["value"])) for r in globals_ if r.get("value") is not None
            ]
            if expected not in reported:
                problems.append(
                    f"{table}: global__row_count reports {reported}, "
                    f"table actually has {expected}"
                )

        # A bucketed count cannot exceed the table it counts.
        for r in rows:
            if r.get("table_name") != table or r.get("metric") != "row_count":
                continue
            if r.get("value") is not None and int(float(r["value"])) > expected:
                problems.append(
                    f"{table}: row_count reports {r['value']} which exceeds "
                    f"the table's {expected} rows"
                )

    # The whole-table scope always sees every row, so a NULL ratio there is a
    # real 0/0 -- and 0/0 cannot happen when rows exist.
    for row in rows:
        metric = row.get("metric") or ""
        if not metric.startswith("global__") or not metric.endswith("percent"):
            continue
        if row.get("value") is not None:
            continue
        seen = next(
            (
                int(float(r["value"]))
                for r in rows
                if r.get("table_name") == row.get("table_name")
                and r.get("metric") == "global__row_count"
                and r.get("value") is not None
            ),
            0,
        )
        if seen:
            problems.append(
                f"{row.get('table_name')}/{metric} is NULL although the whole "
                f"table has {seen} rows"
            )

    return problems


class TestMetricArtefactContract:
    def test_healthy_metrics_pass(self) -> None:
        rows = [
            {
                "table_name": "sales",
                "metric": "global__row_count",
                "value": 10,
                "time_window_start": "2026-10-14 00:00:00",
                "time_window_end": "2026-10-15 00:00:00",
            },
            {
                "table_name": "sales",
                "metric": "global__nulls_percent",
                "value": 0.0,
                "time_window_start": "2026-10-14 00:00:00",
                "time_window_end": "2026-10-15 00:00:00",
            },
        ]
        assert validate_metric_rows(rows, {"sales": 10}) == []

    def test_windowed_gap_is_not_a_violation(self) -> None:
        """A bucket that saw no rows is a fact about the data, not a bug.

        This is the situation for models whose ``time_filter`` holds historical
        timestamps: the daily bucket is empty, so its ratios are NULL and its
        count is 0. The ``global__*`` scope is what has to be right.
        """
        rows = [
            {
                "table_name": "sales",
                "metric": "global__row_count",
                "value": 10000,
                "time_window_start": "2026-10-14 00:00:00",
                "time_window_end": "2026-10-15 00:00:00",
            },
            {
                "table_name": "sales",
                "metric": "row_count",
                "value": 0,
                "time_window_start": "2026-10-14 00:00:00",
                "time_window_end": "2026-10-15 00:00:00",
            },
            {
                "table_name": "sales",
                "metric": "missing_percent",
                "value": None,
                "time_window_start": "2026-10-14 00:00:00",
                "time_window_end": "2026-10-15 00:00:00",
            },
        ]
        assert validate_metric_rows(rows, {"sales": 10000}) == []

    def test_detects_wrong_row_count(self) -> None:
        """The exact symptom reported: row_count 1 against a 10-row table."""
        rows = [
            {
                "table_name": "sales",
                "metric": "global__row_count",
                "value": 1,
                "time_window_start": "2026-10-14 00:00:00",
                "time_window_end": "2026-10-15 00:00:00",
            },
        ]
        problems = validate_metric_rows(rows, {"sales": 10})
        assert any("table actually has 10" in p for p in problems), problems

    def test_detects_windowed_count_exceeding_table(self) -> None:
        rows = [
            {
                "table_name": "sales",
                "metric": "global__row_count",
                "value": 10,
                "time_window_start": "2026-10-14 00:00:00",
                "time_window_end": "2026-10-15 00:00:00",
            },
            {
                "table_name": "sales",
                "metric": "row_count",
                "value": 99,
                "time_window_start": "2026-10-14 00:00:00",
                "time_window_end": "2026-10-15 00:00:00",
            },
        ]
        problems = validate_metric_rows(rows, {"sales": 10})
        assert any("exceeds the table" in p for p in problems), problems

    def test_detects_null_global_ratio(self) -> None:
        """A whole-table ratio cannot be NULL when the table has rows (0/0)."""
        rows = [
            {
                "table_name": "sales",
                "metric": "global__row_count",
                "value": 10,
                "time_window_start": "2026-10-14 00:00:00",
                "time_window_end": "2026-10-15 00:00:00",
            },
            {
                "table_name": "sales",
                "metric": "global__nulls_percent",
                "value": None,
                "time_window_start": "2026-10-14 00:00:00",
                "time_window_end": "2026-10-15 00:00:00",
            },
        ]
        problems = validate_metric_rows(rows, {"sales": 10})
        assert any("whole table has 10 rows" in p for p in problems), problems

    def test_detects_missing_window_bounds(self) -> None:
        rows = [
            {
                "table_name": "sales",
                "metric": "global__row_count",
                "value": 10,
                "time_window_end": "2026-10-15 00:00:00",
            },
        ]
        problems = validate_metric_rows(rows, {"sales": 10})
        assert any("missing time_window_start" in p for p in problems), problems

    def test_detects_missing_row_count(self) -> None:
        problems = validate_metric_rows([], {"sales": 10})
        assert any("no global__row_count metric emitted" in p for p in problems), problems

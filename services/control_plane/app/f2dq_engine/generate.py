"""f2dq generation orchestrator.

This module is the single public entry point for the engine. It
replaces the earlier JSON-stitcher stub with the **real** dbt-driven
flow backed by the f2dq dbt package:

    1. ``dbt run --select package:f2dq --vars {f2dq:time_window_*}``
       Builds every f2dq_* model (f2dq_metrics, f2dq_alerts,
       f2dq_anomalies, f2dq_schema_changes, f2dq_test_history, ...).
    2. ``dbt run-operation f2dq.generate_overview`` writes
       ``overview.json`` (and ``monitored.json``).
    3. ``dbt run-operation f2dq.export_alerts`` writes
       ``alerts.json`` (and refreshes ``monitored.json``).
    4. ``dbt run-operation f2dq.export_tests_history`` writes
       ``tests_history.json``.
    5. When the per-project samples switch is on, read-only ``dbt show``
       queries write ``table_samples.json`` (see ``collect_table_samples``).
    6. ``dbt docs generate`` (or, in the CP pod, the dbt-parse path
       from ``app.dbt_engine.compile``) refreshes ``manifest.json``;
       we copy it to ``dbt_manifest.json``.
    7. ``normalize_f2dq_json_export`` lowercases every top-level key
       (the SPA depends on lowercase).
    8. ``metadata.json`` is written by us.

The single-binary orchestrator from F6 will swap the
``subprocess.run(['dbt', ...])`` calls for in-process
``app.dbt_engine.run_operation`` calls. The shape of this function
stays the same.

Telemetry off by construction. No ``analytics-python`` import, no
``anonymous_tracking`` decorator, no outbound HTTP from the engine.
"""
from __future__ import annotations

import json
import logging
import shutil
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from .utils import (
    detect_namespace,
    normalize_f2dq_json_export,
    resolve_artefact_dir,
    F2DQ_VERSION,
)

_log = logging.getLogger("control_plane.f2dq_engine.generate")


# ---------------------------------------------------------------------------
# Public dataclass — same shape the runner uses
# ---------------------------------------------------------------------------

@dataclass
class GenerateResult:
    """Outcome of a single ``generate`` call.

    ``reports_dir`` is the directory every artefact was written to
    (typically ``/data/reports/<project>``). ``written`` lists the
    artefacts that were successfully written (filename -> bytes).
    """

    project: str
    project_dir: Path
    reports_dir: Path
    written: dict[str, int] = field(default_factory=dict)
    manifest_error: Optional[str] = None
    started_at: str = field(default_factory=lambda: datetime.now(tz=timezone.utc).isoformat())
    finished_at: Optional[str] = None
    duration_seconds: Optional[float] = None
    ok: bool = False
    error: Optional[str] = None
    log_tail: str = ""


def _dbt_log_paths(project_dir: Path) -> list[Path]:
    return [
        project_dir / "logs" / "dbt.log",
        project_dir / "target" / "logs" / "dbt.log",
    ]


def _dbt_log_offsets(project_dir: Path) -> dict[Path, int]:
    out: dict[Path, int] = {}
    for p in _dbt_log_paths(project_dir):
        try:
            out[p] = p.stat().st_size
        except OSError:
            out[p] = 0
    return out


def _read_dbt_log_since(offsets: dict[Path, int], limit: int = 20000) -> str:
    """Return dbt.log text appended since ``offsets`` was captured."""
    chunks: list[str] = []
    for p, start in offsets.items():
        try:
            size = p.stat().st_size
            if size < start:
                start = 0
            begin = max(start, size - limit)
            with p.open("rb") as fh:
                fh.seek(begin)
                chunks.append(fh.read().decode("utf-8", errors="replace"))
        except OSError:
            continue
    return "\n".join(c for c in chunks if c)[-limit:]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

MAX_WINDOW_DAYS = 93
DEFAULT_INTERVAL = "days:1"


class WindowError(ValueError):
    """Requested export window is invalid or wider than ``MAX_WINDOW_DAYS``."""


def _parse_day(value: str, field: str) -> date:
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError as exc:
        raise WindowError(f"{field} must be a date in YYYY-MM-DD format, got {value!r}") from exc


def resolve_window(
    start_date: Optional[str],
    end_date: Optional[str],
    *,
    today: Optional[date] = None,
) -> tuple[str, str]:
    """Return a bounded, inclusive ``(start, end)`` export window.

    Defaults to the current month (first day of the month through today,
    UTC). Only ``end_date`` given: start is the first day of that month.
    Only ``start_date`` given: end is today, or the window maximum,
    whichever comes first. The window never exceeds ``MAX_WINDOW_DAYS``;
    an unbounded "export everything" range is never produced because it
    scans the full history and can stall the control plane.
    """
    today = today or datetime.now(tz=timezone.utc).date()
    end = _parse_day(end_date, "end_date") if end_date else None
    start = _parse_day(start_date, "start_date") if start_date else None
    if end is None:
        end = today
        if start is not None:
            end = min(today, date.fromordinal(start.toordinal() + MAX_WINDOW_DAYS - 1))
    if start is None:
        start = end.replace(day=1)
    if start > end:
        raise WindowError(f"start_date {start} is after end_date {end}")
    days = (end - start).days + 1
    if days > MAX_WINDOW_DAYS:
        raise WindowError(
            f"window {start} → {end} is {days} days; the maximum is {MAX_WINDOW_DAYS} days"
        )
    return start.isoformat(), end.isoformat()


def export_end_date(end: str) -> str:
    """The end date the export macros filter on, for a report that ends on day ``end``.

    f2dq stores a day's metrics in a window that ends at the next midnight, so the
    data of ``end`` has ``time_window_end`` = ``end`` + 1 day.
    """
    return (date.fromisoformat(end) + timedelta(days=1)).isoformat()


def _atomic_write(payload: dict[str, Any], out_path: Path) -> int:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    body = json.dumps(payload, indent=2, sort_keys=False)
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(out_path)
    return len(body.encode("utf-8"))


def _run_dbt_in_process(
    project_dir: Path,
    project_name: str,
    steps: list[tuple],
) -> list[Any]:
    """F6 — run a list of dbt CLI steps in a single Python process.

    Each step is ``(name, args, vars)`` or ``(name, args, vars,
    allow_failure)``. The dbtRunner instance is reused across every step
    in the batch so plugin loading + project init happens once. The
    caller iterates the returned list of :class:`DbtStepResult` and
    raises on the first non-zero rc of a step that is not
    ``allow_failure``.
    """
    from app.dbt_engine import DbtStep, run_dbt_steps

    dbt_steps = []
    for step in steps:
        if len(step) == 4:
            name, args, vars_, allow_failure = step
        else:
            (name, args, vars_) = step
            allow_failure = False
        dbt_steps.append(
            DbtStep(name=name, args=args, vars=vars_, allow_failure=allow_failure)
        )
    return run_dbt_steps(
        project_dir=project_dir,
        steps=dbt_steps,
        project_name=project_name,
    )


def _run_dbt_subprocess(
    cmd: list[str],
    *,
    cwd: Path,
    project_name: str,
    stage: str,
    timeout: int = 1800,
) -> None:
    """Run a single dbt CLI invocation as a subprocess.

    Used for the pre-detect ``dbt deps`` step that bootstraps
    ``dbt_packages/`` for brand-new projects. The in-process
    :func:`_run_dbt_in_process` path takes care of every step after
    dispatch.

    Raises
    ------
    RuntimeError
        dbt returned a non-zero exit code; the error message contains
        the last 30 lines of stderr for diagnosis.
    """
    import os
    import subprocess

    from app.dbt_engine.compile import (
        CompileSubprocessError,
        _home_dir,
        _run_subprocess,
    )

    home = _home_dir(project_name)
    env = {
        **os.environ,
        "PYTHONUNBUFFERED": "1",
        "PYTHONWARNINGS": "ignore",
        "HOME": str(home),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
    }
    try:
        _run_subprocess(cmd, cwd=cwd, project_name=project_name, stage=stage, timeout=timeout)
    except CompileSubprocessError as exc:
        raise RuntimeError(str(exc)) from exc


def _parse_dbt_project_target_path(project_dir: Path) -> str:
    """Read the ``target-path`` from the project's ``dbt_project.yml``."""
    import yaml

    cfg_path = project_dir / "dbt_project.yml"
    if not cfg_path.is_file():
        return "target"
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    return cfg.get("target-path", "target")


def _read_dbt_project_dict(project_dir: Path) -> dict[str, Any]:
    """Return the parsed ``dbt_project.yml`` as a dict (empty on failure).

    The f2dq SPA's ``Dashboard.tsx`` calls
    ``formatDbtData(graphData, metaData?.project_dict?.name)`` and
    uses that package name to decide which macros belong to "the
    project" vs "the dbt package".  Without ``project_dict.name``
    every macro is filtered out, so the Macros page and the macro
    edges on the lineage graph render empty.  We therefore embed the
    parsed dbt_project.yml under ``project_dict`` in metadata.json.

    Returns ``{}`` when the file is missing or unparseable — the SPA
    then falls back to "no package matches", which is the same
    behaviour as a metadata file that lacks the key.
    """
    try:
        import yaml
    except ImportError:  # pragma: no cover - PyYAML is a hard dep
        return {}
    cfg_path = project_dir / "dbt_project.yml"
    if not cfg_path.is_file():
        return {}
    try:
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return cfg if isinstance(cfg, dict) else {}


def _write_metadata(result: GenerateResult, files: list[str], extra: dict[str, Any] | None = None) -> None:
    project_dict = _read_dbt_project_dict(result.project_dir)
    payload: dict[str, Any] = {
        "generated_at": result.finished_at or datetime.now(tz=timezone.utc).isoformat(),
        "started_at": result.started_at,
        "duration_seconds": result.duration_seconds,
        "project": result.project,
        "project_dir": str(result.project_dir),
        "reports_dir": str(result.reports_dir),
        "manifest_ok": result.manifest_error is None,
        "manifest_error": result.manifest_error,
        "f2dq_version": F2DQ_VERSION,
        "engine": "fast2dev_f2dq",
        "files": sorted(files),
    }
    # The f2dq SPA reads ``project_dict.name`` to
    # decide which manifest macros belong to the project package.
    # Omitting it silently empties the Macros page and the macro
    # edges on the lineage graph.
    if project_dict:
        payload["project_dict"] = project_dict
    if extra:
        payload.update(extra)
    out = result.reports_dir / "metadata.json"
    result.written["metadata.json"] = _atomic_write(payload, out)


def _record_size(payload: dict[str, Any], out_path: Path) -> int:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(payload, indent=2, sort_keys=False)
    out_path.write_text(body, encoding="utf-8")
    return len(body.encode("utf-8"))


def _safe_load_json(path: Path) -> list[dict[str, Any]]:
    """Best-effort JSON list loader; returns [] on any failure."""
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if isinstance(data, dict):
        # Some artefacts (e.g. ``schema_changes.json``) wrap the list
        # under a known key; unwrap defensively.
        for key in ("schema_changes", "drifts", "changes", "items", "data"):
            if isinstance(data.get(key), list):
                return [r for r in data[key] if isinstance(r, dict)]
    return []


def _write_tables_index(
    *,
    reports_dir: Path,
    overview_path: Path,
    tests_path: Path,
    schema_path: Path,
    alerts_path: Path,
) -> None:
    """F5 — emit a one-row-per-model pre-aggregation.

    For a 200-model project, this file is ~30 KB and the SPA's
    TablesPage can render the whole list from this single fetch
    (the full ``overview.json`` is only fetched when the operator
    drills into a single model).

    Each row::

        {
            "table": "sales",
            "status": "ok" | "warn" | "fail" | "unknown",
            "freshness_score": 0.95,
            "last_run_time": "2026-10-06T18:06:09+00:00",
            "metric_count": 12,
            "anomaly_count": 0,
            "alert_count": 1,
            "schema_change_count": 0,
            "failed_test_count": 0,
        }

    Best-effort: if any source file is missing the row is still
    emitted with default zeros; the SPA falls back to "—" for
    unknown values.
    """
    overview = _safe_load_json(overview_path)
    tests = _safe_load_json(tests_path)
    schema = _safe_load_json(schema_path)
    alerts = _safe_load_json(alerts_path)

    by_table: dict[str, dict[str, Any]] = {}

    def row_for(table: str) -> dict[str, Any]:
        table = str(table).replace("`", "").replace('"', "")
        return by_table.setdefault(
            table,
            {
                "table": table,
                "status": "unknown",
                "freshness_score": None,
                "last_run_time": None,
                "metric_count": 0,
                "anomaly_count": 0,
                "alert_count": 0,
                "schema_change_count": 0,
                "failed_test_count": 0,
            },
        )

    overview_schema_changes = 0
    has_anomaly_rows = any(r.get("type") == "anomaly" for r in overview)
    for r in overview:
        # overview rows are typed (``type`` is alert/metric/schema_change/schema).
        rtype = r.get("type")
        table = r.get("table_name") or r.get("model") or r.get("name")
        if not table:
            continue
        row = row_for(table)
        if rtype == "metric":
            row["metric_count"] += 1
        elif rtype == "alert":
            row["alert_count"] += 1
        elif rtype == "schema_change":
            row["schema_change_count"] += 1
            overview_schema_changes += 1
        elif rtype == "anomaly":
            row["anomaly_count"] += 1
        # Anomaly is signalled by an alert whose data carries
        # ``z_score_value`` (engine-specific).
        if rtype == "alert" and not has_anomaly_rows:
            try:
                payload = json.loads(r.get("data", "{}"))
            except (TypeError, ValueError):
                payload = {}
            if isinstance(payload, dict) and payload.get("z_score_value"):
                row["anomaly_count"] += 1

    has_alert_rows = any(r.get("type") == "alert" for r in overview)

    for t in tests:
        table = t.get("table_name") or t.get("model")
        if not table:
            continue
        row = row_for(table)
        status = (t.get("status") or "").lower()
        if status == "fail":
            row["failed_test_count"] += 1

    for s in schema:
        table = s.get("table_name")
        if not table:
            continue
        row = row_for(table)
        if not overview_schema_changes:
            row["schema_change_count"] += 1

    for a in alerts:
        table = a.get("model") or a.get("table")
        if not table:
            continue
        row = row_for(table)
        if not has_alert_rows:
            row["alert_count"] += 1

    # Compute a coarse ``status`` per row.
    for r in by_table.values():
        if r["failed_test_count"] > 0:
            r["status"] = "fail"
        elif r["anomaly_count"] > 0 or r["alert_count"] > 0:
            r["status"] = "warn"
        else:
            r["status"] = "ok"

    payload = {
        "tables": sorted(by_table.values(), key=lambda r: r["table"]),
        "generated_at": datetime.now(tz=timezone.utc).isoformat(),
        "version": F2DQ_VERSION,
    }
    out = reports_dir / "tables_index.json"
    out.write_text(
        json.dumps(payload, indent=2, sort_keys=False),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

_SAMPLE_ROWS = 10
_TEXT_TYPES = frozenset({
    "CHARACTER VARYING", "VARCHAR", "CHARACTER", "CHAR", "BPCHAR", "TEXT", "STRING",
})
_NUMERIC_TYPES = frozenset({
    "SMALLINT", "INTEGER", "INT", "BIGINT", "TINYINT", "BYTEINT", "HUGEINT",
    "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT", "UHUGEINT", "INT64",
    "DECIMAL", "NUMERIC", "BIGNUMERIC", "NUMBER", "REAL", "FLOAT", "FLOAT4",
    "FLOAT8", "FLOAT64", "DOUBLE", "DOUBLE PRECISION", "ENUM",
})


def _sampled_type(data_type: Any) -> bool:
    """Text and numeric columns are sampled, as in f2dq's own sampler."""
    base = str(data_type or "").split("(")[0].strip().upper()
    return base in _TEXT_TYPES or base in _NUMERIC_TYPES


def _plain_name(relation: str) -> str:
    return relation.replace("`", "").replace('"', "").lower()


def _write_json_list(rows: list[dict[str, Any]], out_path: Path) -> int:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp.write_text(json.dumps(rows, indent=2, sort_keys=False), encoding="utf-8")
    tmp.replace(out_path)
    return out_path.stat().st_size


def _sample_queries(f2dq_dir: Path) -> list[tuple[str, str]]:
    """``(table_name, sql)`` per monitored table, from the exported artefacts.

    The monitored relations come from ``monitored.json`` and their column types
    from the ``schema`` rows of ``overview.json``, so no extra metadata query runs.
    """
    columns: dict[str, dict[str, Any]] = {}
    for row in _safe_load_json(f2dq_dir / "overview.json"):
        if row.get("type") != "schema" or not row.get("table_name") or not row.get("column_name"):
            continue
        try:
            data = json.loads(row.get("data") or "{}")
        except (TypeError, ValueError):
            data = {}
        columns.setdefault(row["table_name"], {})[row["column_name"]] = (data or {}).get("data_type")

    queries: list[tuple[str, str]] = []
    for row in _safe_load_json(f2dq_dir / "monitored.json"):
        relation = row.get("model")
        if not relation:
            continue
        cols = sorted(c for c, t in columns.get(relation, {}).items() if _sampled_type(t))
        if not cols:
            continue
        # Inline SQL is Jinja-rendered by dbt, so the adapter quotes each column for its warehouse.
        selected = ", ".join("{{ adapter.quote(%s) }}" % json.dumps(c) for c in cols)
        sql = f"select {selected} from {relation}"
        if row.get("time_filter"):
            sql += f" order by {row['time_filter']} desc"
        # ``dbt show --limit`` adds the row limit itself.
        queries.append((_plain_name(relation), sql))
    return queries


def collect_table_samples(project_dir: Path, f2dq_dir: Path) -> list[dict[str, Any]]:
    """Read up to 10 rows per monitored table with read-only ``dbt show`` queries.

    The admin switch decides whether samples exist; the project's
    ``f2dq:store_table_samples`` var only affects the warehouse copy f2dq keeps.
    A table whose query fails is left out instead of failing the whole run.
    """
    queries = _sample_queries(f2dq_dir)
    if not queries:
        return []
    steps = [
        (f"sample_{i}", ["show", "--inline", sql, "--limit", str(_SAMPLE_ROWS)], None, True)
        for i, (_, sql) in enumerate(queries)
    ]
    step_results = _run_dbt_in_process(project_dir, project_dir.name, steps)
    sampled_on = datetime.now(tz=timezone.utc).isoformat()
    samples: list[dict[str, Any]] = []
    for (table_name, _), step_result in zip(queries, step_results):
        if not step_result.ok or step_result.rows is None:
            _log.warning("table sample skipped for %s: %s", table_name, step_result.stderr_tail[-300:])
            continue
        rows = [{str(k).lower(): v for k, v in r.items()} for r in step_result.rows]
        samples.append({
            "table_name": table_name,
            "sample_data": json.dumps(rows, default=str),
            "sampled_on": sampled_on,
        })
    return samples


def clear_table_samples(*dirs: Path) -> None:
    """Overwrite ``table_samples.json`` in each directory with an empty artefact."""
    for directory in dirs:
        if Path(directory).is_dir():
            _atomic_write({"samples": []}, Path(directory) / "table_samples.json")


def generate(
    *,
    project_dir: Path,
    reports_dir: Path,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    interval: Optional[str] = DEFAULT_INTERVAL,
    dbt_vars: Optional[dict[str, Any]] = None,
    skip_dbt_run: bool = False,
    skip_docs_generate: bool = True,
    table_samples: bool = True,
) -> GenerateResult:
    """Run the full f2dq generation pipeline for a single dbt project.

    ``table_samples=False`` (the per-project admin switch) skips the sample
    export and replaces any earlier ``table_samples.json`` with an empty one,
    so no sample rows stay on disk.

    ``project_dir`` must point at the project root containing
    ``dbt_project.yml``. ``reports_dir`` is the directory the artefacts
    go into. We do not clean it; the JSON writes are atomic (tmp +
    replace) so overlapping runs are safe.

    ``start_date`` and ``end_date`` default to the dbt package's
    default time window (yesterday → today). ``interval`` is
    ``days:1`` by default; the dbt package also accepts ``hours:1``.
    ``dbt_vars`` are forwarded to every dbt invocation. ``skip_dbt_run``
    is for tests that want to drive the JSON-export steps only
    (after a manual ``dbt run --select package:f2dq``).
    """
    project_dir = Path(project_dir).resolve()
    reports_dir = Path(reports_dir).resolve()
    interval = interval or DEFAULT_INTERVAL
    # The runner already passes the per-project reports
    # directory (``reports_dir(name)`` → ``/data/reports/<name>``),
    # so the engine should write its artefacts DIRECTLY into
    # ``reports_dir``. The earlier ``reports_dir / project_dir.name``
    # double-nest put everything under ``/data/reports/<name>/<name>/``
    # and the FastAPI router (``reports_dir(name) / filename``) then
    # 404'd every read because the file was one level too deep. Write
    # flat and let the runner own the per-project isolation.
    project_reports_dir = reports_dir
    started = datetime.now(tz=timezone.utc)

    result = GenerateResult(
        project=project_dir.name,
        project_dir=project_dir,
        reports_dir=project_reports_dir,
        started_at=started.isoformat(),
    )

    if not (project_dir / "dbt_project.yml").is_file():
        result.error = f"no dbt_project.yml at {project_dir}"
        result.finished_at = datetime.now(tz=timezone.utc).isoformat()
        result.duration_seconds = (datetime.now(tz=timezone.utc) - started).total_seconds()
        _log.warning("skipping %s: %s", project_dir, result.error)
        return result

    project_reports_dir.mkdir(parents=True, exist_ok=True)
    target_dir = project_dir / _parse_dbt_project_target_path(project_dir)
    # Writes always go to target/f2dq/.
    f2dq_dir = resolve_artefact_dir(target_dir, for_write=True)

    dbt_vars = dict(dbt_vars or {})
    log_offsets = _dbt_log_offsets(project_dir)

    try:
        # Ensure a quality package is
        # installed before namespace dispatch. ``dbt deps`` is fast
        # (2-3s cached, ~30s cold). Run when ``dbt_packages/`` is
        # missing OR when detect_namespace cannot find f2dq
        # (stale tree after a packages.yml change).
        need_deps = not (project_dir / "dbt_packages").is_dir()
        if not need_deps:
            try:
                detect_namespace(project_dir)
            except (FileNotFoundError, RuntimeError):
                need_deps = True
        if need_deps:
            _log.info(
                "f2dq generate: installing packages for %s via dbt deps",
                project_dir.name,
            )
            from app.dbt_engine.compile import _lock_for

            with _lock_for(project_dir.name):
                _run_dbt_subprocess(
                    ["dbt", "deps", "--no-version-check"],
                    cwd=project_dir,
                    project_name=project_dir.name,
                    stage="dbt deps",
                )

        try:
            namespace = detect_namespace(project_dir)
        except (FileNotFoundError, RuntimeError) as ns_exc:
            result.error = (
                f"namespace dispatch failed: {ns_exc}; "
                f"add the dbt-f2dq tarball to packages.yml "
                f"and run `dbt deps` before regenerating"
            )
            raise

        _log.info(
            "f2dq generate: project=%s detected namespace=%s",
            project_dir.name, namespace,
        )

        # Build the dbt step list up-front so we can hand it to
        # run_dbt_steps in a single Python-process invocation (F6).
        import yaml

        steps: list[tuple[str, list[str], dict[str, Any] | None]] = []

        if not skip_dbt_run:
            # Build the warehouse tables the run-operations read from.
            # ``--select package:<ns>`` matches every model in whichever
            # package this project has installed.
            steps.append((
                f"run_{namespace}_models",
                ["run", "--select", f"package:{namespace}"],
                dbt_vars or None,
            ))

            # Run the project's own tests BEFORE the export macros, so
            # ``save_test_history`` (an on-run-end hook) can record the
            # results and ``export_tests_history`` can then read them.
            #
            # Without this step the hook never fired during a
            # regeneration: it only runs for ``flags.WHICH`` in
            # (test, build), and this pipeline only ever invoked
            # ``run`` / ``run-operation`` / ``compile`` / ``docs``. The
            # artefact therefore kept re-exporting whatever an earlier CI
            # or orchestration run had left behind, and a regeneration
            # could never report its own test results.
            #
            # ``allow_failure`` is the whole point: ``dbt test`` exits
            # non-zero exactly when it CATCHES bad data.
            steps.append((
                "run_project_tests",
                ["test", "--exclude", f"package:{namespace}"],
                dbt_vars or None,
                True,
            ))

        # 2-5. JSON export macros. Each writes one file into f2dq_dir.
        #
        # Bounded window: current month by default, never wider than
        # MAX_WINDOW_DAYS (see ``resolve_window``).
        _resolved_start, _resolved_end = resolve_window(start_date, end_date)
        _export_end = export_end_date(_resolved_end)
        export_steps: list[tuple[str, str, dict[str, Any]]] = [
            (
                f"{namespace}.generate_overview",
                "overview.json",
                {
                    "start_date": _resolved_start,
                    "end_date": _export_end,
                    "interval": interval,
                    "overview_path": str(f2dq_dir / "overview.json"),
                    "monitored_path": str(f2dq_dir / "monitored.json"),
                },
            ),
            (
                f"{namespace}.export_alerts",
                "alerts.json",
                {
                    "start_date": _resolved_start,
                    "end_date": _export_end,
                    "alerts_path": str(f2dq_dir / "alerts.json"),
                    "monitored_path": str(f2dq_dir / "monitored.json"),
                },
            ),
            (
                f"{namespace}.export_tests_history",
                "tests_history.json",
                {
                    "start_date": _resolved_start,
                    "end_date": _export_end,
                    "tests_history_path": str(f2dq_dir / "tests_history.json"),
                },
            ),
        ]

        for macro_name, filename, args in export_steps:
            steps.append((
                f"run_op_{macro_name}",
                ["run-operation", macro_name, "--args", yaml.dump(args)],
                dbt_vars or None,
            ))

        # Each ``run-operation`` above rewrites ``target/manifest.json``, and a
        # run-operation compiles no nodes -- so the manifest left on disk is
        # uncompiled. ``dbt_manifest.json`` is copied from it at the end of this
        # function, which is why the SPA's "Compiled SQL" pane came out empty
        # for every model even though the raw SQL rendered fine. Recompile
        # before we copy.
        #
        # The quality package is excluded on purpose: its metric models call
        # ``run_query`` at render time to compute the metrics as a side effect,
        # so a bare ``dbt compile`` would re-run the entire metric computation.
        # The SPA only shows the project's own models and tests, which this
        # does cover.
        if not skip_dbt_run:
            steps.append((
                "compile_for_manifest",
                ["compile", "--exclude", f"package:{namespace}"],
                dbt_vars or None,
            ))

        if not skip_docs_generate:
            steps.append((
                "dbt_docs_generate",
                ["docs", "generate"],
                dbt_vars or None,
            ))

        # F6 — single in-process pipeline
        if steps:
            step_results = _run_dbt_in_process(
                project_dir, project_dir.name, steps
            )
            for step_result in step_results:
                if step_result.ok:
                    continue
                if step_result.allow_failure:
                    # A tolerated non-zero — e.g. ``dbt test`` reporting
                    # that it caught bad data. Keep going so the export
                    # steps can surface the failure to the UI.
                    _log.info(
                        "dbt step %s returned rc=%d (allow_failure); continuing",
                        step_result.name, step_result.returncode,
                    )
                    continue
                raise RuntimeError(
                    f"dbt step {step_result.name} failed (rc={step_result.returncode})\n"
                    f"stdout: {step_result.stdout_tail}\nstderr: {step_result.stderr_tail}"
                )

        # Re-stat the export files (the dbt steps have all run; the
        # files should now be on disk). They are written by the f2dq
        # macros into ``<project>/target/f2dq/``; we copy each one
        # into ``project_reports_dir`` (the FastAPI router serves from
        # there) so the SPA can fetch them via the public endpoint.
        # The ``target/f2dq/`` copy is kept for dbt run-inspectability.
        #
        # We also include ``monitored.json`` (a side-effect of
        # ``save_monitored`` inside ``generate_overview`` and
        # ``export_alerts``) and ``schema_changes.json`` (the SPA
        # reads it as a sibling artefact). These are not in the
        # ``export_steps`` list above because they are produced as
        # side effects rather than via a dedicated run-operation
        # macro.
        all_export_files: list[tuple[str, str]] = [
            (macro_name, filename) for macro_name, filename, _ in export_steps
        ] + [
            ("save_monitored", "monitored.json"),
            ("schema_changes", "schema_changes.json"),
        ]
        for macro_name, filename in all_export_files:
            src = f2dq_dir / filename
            if not src.is_file():
                # ``monitored.json`` / ``schema_changes.json`` may be
                # absent on cold runs; log and continue instead of
                # raising so a partial regen still produces a usable
                # artefact set.
                _log.info(
                    "skipping missing side-effect artefact %s for %s",
                    filename, project_dir.name,
                )
                continue
            normalize_f2dq_json_export(str(src))
            dst = project_reports_dir / filename
            try:
                shutil.copyfile(src, dst)
            except OSError as copy_exc:
                raise RuntimeError(
                    f"failed to copy {src} -> {dst}: {copy_exc}"
                ) from copy_exc
            result.written[filename] = dst.stat().st_size

        if table_samples:
            samples = collect_table_samples(project_dir, f2dq_dir)
            _write_json_list(samples, f2dq_dir / "table_samples.json")
            result.written["table_samples.json"] = _write_json_list(
                samples, project_reports_dir / "table_samples.json"
            )
        else:
            clear_table_samples(project_reports_dir, f2dq_dir)
            result.written["table_samples.json"] = (project_reports_dir / "table_samples.json").stat().st_size

        # F5 — write the pre-aggregated tables_index.json so the SPA
        # picker can render 200 model cards from a single ~30 KB fetch
        # instead of the full ~6 MB overview.json.
        _write_tables_index(
            reports_dir=project_reports_dir,
            overview_path=f2dq_dir / "overview.json",
            tests_path=f2dq_dir / "tests_history.json",
            schema_path=f2dq_dir / "schema_changes.json",
            alerts_path=f2dq_dir / "alerts.json",
        )
        index_path = project_reports_dir / "tables_index.json"
        if index_path.is_file():
            result.written["tables_index.json"] = index_path.stat().st_size

        # 6. dbt docs generate — handled in the in-process pipeline
        # above (the ``dbt_docs_generate`` step). We just copy the
        # manifest here.
        manifest_src = target_dir / "manifest.json"
        if manifest_src.is_file():
            dst = project_reports_dir / "dbt_manifest.json"
            shutil.copyfile(manifest_src, dst)
            result.written["dbt_manifest.json"] = dst.stat().st_size
        else:
            # No manifest yet — write a placeholder so consumers don't 404
            placeholder = {"manifest_ok": False, "error": "no target/manifest.json yet"}
            path = project_reports_dir / "dbt_manifest.json"
            result.written["dbt_manifest.json"] = _record_size(placeholder, path)
            result.manifest_error = "no target/manifest.json yet"

        # When ``skip_dbt_run=True`` (the read-only
        # control-plane path) none of the run-operation macros
        # fired, so the JSON artefacts (``overview.json``,
        # ``alerts.json``, ``tests_history.json``,
        # ``table_samples.json``, ``monitored.json``) are absent.
        # The SPA's ``DashboardProviderBridge`` fetches all six by
        # filename and Object.entries() crashes on ``null`` /
        # ``undefined`` (the bug the user reported as
        # "Cannot convert undefined or null to object"). We write
        # minimal but valid stubs here so the SPA can render
        # "no data yet" instead of crashing on a 404.
        if skip_dbt_run:
            for filename, stub in (
                ("overview.json", {
                    "tables": [],
                    "monitored": [],
                    "monitored_tables": [],
                    "anomalies": [],
                    "alerts": [],
                    "freshness": {},
                    "schema_changes": [],
                    "schema_drifts": [],
                    "metadata": {},
                    "metrics": {},
                }),
                ("alerts.json", {"alerts": [], "anomalies": [], "metrics": {}, "schema_changes": [], "version": "f2dq-readonly"}),
                ("tests_history.json", {"tests": [], "results": [], "test_history": [], "history": [], "version": "f2dq-readonly"}),
                ("table_samples.json", {"samples": []}),
                ("monitored.json", {"monitored": [], "tables": [], "monitored_tables": [], "generated_at": result.finished_at, "version": "f2dq-readonly"}),
            ):
                dst = project_reports_dir / filename
                if not dst.is_file():
                    result.written[filename] = _atomic_write(stub, dst)

        # 7. metadata.json — include the export window so Settings →
        # Timeline can render start_date / end_date / interval.
        result.finished_at = datetime.now(tz=timezone.utc).isoformat()
        result.duration_seconds = (datetime.now(tz=timezone.utc) - started).total_seconds()
        result.ok = True
        window_args = {
            "start_date": _resolved_start,
            "end_date": _resolved_end,
            "interval": interval,
        }
        _write_metadata(
            result,
            list(result.written.keys()),
            extra={"f2dq_args": window_args},
        )

        _log.info(
            "f2dq generate ok: %s -> %s (%d files, %.1fs)",
            project_dir.name,
            project_reports_dir,
            len(result.written),
            result.duration_seconds or 0.0,
        )
        return result

    except Exception as exc:  # noqa: BLE001
        result.error = repr(exc)
        result.log_tail = _read_dbt_log_since(log_offsets)
        result.finished_at = datetime.now(tz=timezone.utc).isoformat()
        result.duration_seconds = (datetime.now(tz=timezone.utc) - started).total_seconds()
        result.ok = False
        _log.exception("f2dq generate failed for %s", project_dir)
        # Still try to write metadata so the SPA can show the error.
        try:
            try:
                _ws, _we = resolve_window(start_date, end_date)
            except WindowError:
                _ws, _we = start_date, end_date
            window_args = {
                "start_date": _ws,
                "end_date": _we,
                "interval": interval,
            }
            _write_metadata(
                result,
                list(result.written.keys()),
                extra={"f2dq_args": window_args},
            )
        except Exception:  # noqa: BLE001
            _log.warning("could not write metadata on failure path")
        return result


def generate_for(
    name: str,
    *,
    projects_root: Path,
    reports_root: Path,
    **kwargs: Any,
) -> GenerateResult:
    """Convenience: locate ``<projects_root>/<name>`` and call :func:`generate`."""
    project_dir = Path(projects_root) / name
    reports = Path(reports_root) / name
    return generate(project_dir=project_dir, reports_dir=reports, **kwargs)

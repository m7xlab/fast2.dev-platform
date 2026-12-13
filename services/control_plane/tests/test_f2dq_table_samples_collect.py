"""Table samples collected by the control plane with read-only ``dbt show`` queries."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import importlib

engine = importlib.import_module("app.dbt_engine.compile")
from app.f2dq_engine import generate as gen

REL = '"m7xlab_data"."marts"."trips"'
REL_NO_COLS = '"m7xlab_data"."marts"."flags"'


def _schema_row(table: str, column: str, data_type: str) -> dict[str, Any]:
    return {
        "type": "schema",
        "table_name": table,
        "column_name": column,
        "data": json.dumps({"data_type": data_type, "is_nullable": "true"}),
    }


@pytest.fixture
def f2dq_dir(tmp_path: Path) -> Path:
    d = tmp_path / "target" / "f2dq"
    d.mkdir(parents=True)
    (d / "overview.json").write_text(json.dumps([
        _schema_row(REL, "trip_id", "VARCHAR"),
        _schema_row(REL, "distance_km", "DECIMAL(10,2)"),
        _schema_row(REL, "started_at", "TIMESTAMP"),
        _schema_row(REL, "is_valid", "BOOLEAN"),
        _schema_row(REL_NO_COLS, "is_valid", "BOOLEAN"),
        {"type": "metric", "table_name": REL, "column_name": "trip_id", "data": "{}"},
    ]))
    (d / "monitored.json").write_text(json.dumps([
        {"model": REL, "time_filter": "started_at"},
        {"model": REL_NO_COLS, "time_filter": None},
    ]))
    return d


def test_queries_sample_text_and_numeric_columns_only(f2dq_dir: Path) -> None:
    assert gen._sample_queries(f2dq_dir) == [(
        "m7xlab_data.marts.trips",
        f'select {{{{ adapter.quote("distance_km") }}}}, {{{{ adapter.quote("trip_id") }}}} from {REL} order by started_at desc',
    )]


@pytest.mark.parametrize("adapter,expected", [
    ("duckdb", 'select "Total", "end", "order id" from t'),
    ("postgres", 'select "Total", "end", "order id" from t'),
])
def test_reserved_and_spaced_column_names_are_quoted_by_the_adapter(adapter: str, expected: str, tmp_path: Path) -> None:
    import jinja2
    d = tmp_path / "f2dq"
    d.mkdir()
    (d / "overview.json").write_text(json.dumps([
        _schema_row("t", "end", "VARCHAR"), _schema_row("t", "order id", "INTEGER"), _schema_row("t", "Total", "DOUBLE"),
    ]))
    (d / "monitored.json").write_text(json.dumps([{"model": "t", "time_filter": None}]))
    [(_, sql)] = gen._sample_queries(d)
    quote = {"duckdb": lambda c: f'"{c}"', "postgres": lambda c: f'"{c}"'}[adapter]
    rendered = jinja2.Environment(autoescape=jinja2.select_autoescape(default_for_string=False, default=False)).from_string(sql).render(
        adapter=type("A", (), {"quote": staticmethod(quote)}))
    assert rendered == expected


@pytest.mark.parametrize("data_type,sampled", [
    ("VARCHAR", True), ("STRING", True), ("character varying", True), ("TEXT", True),
    ("INT64", True), ("NUMBER(38,0)", True), ("DOUBLE", True), ("HUGEINT", True),
    ("TIMESTAMP", False), ("DATE", False), ("BOOLEAN", False), ("STRUCT", False), (None, False),
])
def test_sampled_types_cover_every_warehouse(data_type: Any, sampled: bool) -> None:
    assert gen._sampled_type(data_type) is sampled


def test_collect_writes_the_f2dq_artefact_shape(f2dq_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    def _run(project_dir: Path, name: str, steps: list[tuple]) -> list[Any]:
        seen.extend(steps)
        return [SimpleNamespace(ok=True, rows=[{"TRIP_ID": "a", "DISTANCE_KM": 1.5}], stderr_tail="")]

    monkeypatch.setattr(gen, "_run_dbt_in_process", _run)
    samples = gen.collect_table_samples(f2dq_dir.parent.parent, f2dq_dir)

    assert seen[0][1][:2] == ["show", "--inline"] and seen[0][3] is True
    assert len(samples) == 1
    assert samples[0]["table_name"] == "m7xlab_data.marts.trips"
    assert json.loads(samples[0]["sample_data"]) == [{"trip_id": "a", "distance_km": 1.5}]
    assert samples[0]["sampled_on"]


def test_failed_query_leaves_the_table_out(f2dq_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        gen, "_run_dbt_in_process",
        lambda *a: [SimpleNamespace(ok=False, rows=None, stderr_tail="permission denied")],
    )
    assert gen.collect_table_samples(f2dq_dir.parent.parent, f2dq_dir) == []


def test_no_monitored_tables_runs_no_query(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _fail(*_a: Any) -> list[Any]:
        raise AssertionError("no dbt call expected")

    monkeypatch.setattr(gen, "_run_dbt_in_process", _fail)
    assert gen.collect_table_samples(tmp_path, tmp_path) == []


def test_rows_from_show_stdout() -> None:
    out = 'noise\n{"show": [{"a": 1, "b": "x"}]}\n'
    assert engine._rows_from_stdout(out) == [{"a": 1, "b": "x"}]
    assert engine._rows_from_stdout("no json here") is None


def test_rows_from_runner_result() -> None:
    from decimal import Decimal

    table = SimpleNamespace(column_names=["a", "b"], rows=[(Decimal("1.50"), None)])
    resp = SimpleNamespace(result=SimpleNamespace(results=[SimpleNamespace(agate_table=table)]))
    assert engine._rows_from_runner(resp) == [{"a": "1.50", "b": None}]
    assert engine._rows_from_runner(SimpleNamespace(result=None)) is None

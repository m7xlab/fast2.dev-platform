"""f2dq generate failures caused by not-yet-built warehouse objects."""
from __future__ import annotations

import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.services.quality import runner as runner_mod
from app.services.quality.registry import ProjectSummary
from app.services.quality.waiting import (
    WAITING_MESSAGE,
    WAITING_STATUS,
    detect_missing_object,
    waiting_message,
)


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "Not found: Dataset acme-dev:prod_data_quality_analytics_team was not found in location europe-north1",
            "acme-dev:prod_data_quality_analytics_team",
        ),
        ("404 Not found: Table proj:ds.f2dq_alerts was not found", "proj:ds.f2dq_alerts"),
        (
            "002003 (02000): SQL compilation error:\nObject 'DB.DQ.F2DQ_ALERTS' does not exist or not authorized.",
            "DB.DQ.F2DQ_ALERTS",
        ),
        ("Schema 'DB.DQ' does not exist or not authorized.", "DB.DQ"),
        ('relation "dq.f2dq_alerts" does not exist', "dq.f2dq_alerts"),
        ('schema "prod_data_quality" does not exist', "prod_data_quality"),
        ("Invalid object name 'dq.f2dq_alerts'.", "dq.f2dq_alerts"),
        ("Catalog Error: Table with name f2dq_alerts does not exist!", "f2dq_alerts"),
        ("Catalog Error: Schema with name prod_data_quality does not exist!", "prod_data_quality"),
        (
            'Catalog Error: Table with name "dq.f2dq_alerts" does not exist because schema "dq" does not exist.',
            "dq.f2dq_alerts",
        ),
    ],
)
def test_detects_missing_objects(text, expected):
    assert detect_missing_object(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "RuntimeError('dbt step run_op_f2dq.generate_overview failed (rc=1)\\nstdout: \\nstderr: ')",
        "Access Denied: Project x: User does not have bigquery.jobs.create permission",
        "Compilation Error in macro generate_overview: unexpected '}'",
        "Could not find profile named 'sales'",
    ],
)
def test_real_errors_stay_errors(text):
    assert detect_missing_object(text) is None


def test_waiting_message_names_object():
    assert waiting_message("ds.t").startswith(WAITING_MESSAGE)
    assert "ds.t" in waiting_message("ds.t")
    assert waiting_message("") == WAITING_MESSAGE


def test_summary_exposes_waiting_flag():
    s = ProjectSummary(
        name="p", path="/x", last_run_at=datetime.now(timezone.utc),
        last_status=WAITING_STATUS, last_error=waiting_message("ds"),
        enabled=True, cron="0 6 * * *",
    )
    d = s.to_dict()
    assert d["last_status"] == "waiting_for_data"
    assert d["waiting_for_data"] is True
    assert d["status_message"].startswith("No data yet")

    s.last_status = "error"
    d = s.to_dict()
    assert d["waiting_for_data"] is False and d["status_message"] is None


def test_read_dbt_log_since_only_new_text(tmp_path: Path):
    from app.f2dq_engine.generate import _dbt_log_offsets, _read_dbt_log_since

    log = tmp_path / "logs" / "dbt.log"
    log.parent.mkdir()
    log.write_text("old Not found: Dataset a:b\n")
    offsets = _dbt_log_offsets(tmp_path)
    with log.open("a") as fh:
        fh.write("Not found: Dataset c:d was not found\n")
    text = _read_dbt_log_since(offsets)
    assert "c:d" in text and "a:b" not in text


def _run(monkeypatch, tmp_path, gen_result):
    calls: dict[str, list] = {"finished": [], "notify": [], "metrics": []}
    r = runner_mod.RegenerationRunner.__new__(runner_mod.RegenerationRunner)
    import threading

    r._statuses, r._lock, r._inflight = {}, threading.Lock(), {}
    monkeypatch.setattr(r, "_db_open_run", lambda *a: 1)
    monkeypatch.setattr(r, "_db_close_run", lambda *a, **k: None)
    monkeypatch.setattr(r, "_db_mark_finished", lambda n, **k: calls["finished"].append(k))
    monkeypatch.setattr(r, "_notify_new_alerts", lambda n: calls["notify"].append(n))
    monkeypatch.setattr(r, "_db_update_metrics", lambda n: calls["metrics"].append(n))
    monkeypatch.setattr(runner_mod, "PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr(runner_mod, "reports_dir", lambda n: tmp_path / "r" / n)
    monkeypatch.setattr(runner_mod, "_quality_package_installed", lambda p: True)

    import importlib

    compile_mod = importlib.import_module("app.dbt_engine.compile")
    gen_mod = importlib.import_module("app.f2dq_engine.generate")

    monkeypatch.setattr(compile_mod, "compile", lambda *a, **k: types.SimpleNamespace(ok=True, error=None))
    monkeypatch.setattr(gen_mod, "generate", lambda **k: gen_result)
    status = r._run_blocking("sales", "cron")
    return status, calls


def test_runner_waiting_for_data_no_notification(monkeypatch, tmp_path):
    res = types.SimpleNamespace(
        ok=False,
        error="RuntimeError('dbt step run_op_f2dq.generate_overview failed (rc=1)\\nstdout: \\nstderr: ')",
        log_tail="Not found: Dataset acme-dev:prod_dq was not found in location europe-north1",
    )
    status, calls = _run(monkeypatch, tmp_path, res)
    assert status.state == WAITING_STATUS
    assert "acme-dev:prod_dq" in status.error
    assert calls["notify"] == [] and calls["metrics"] == []
    assert calls["finished"][-1]["status"] == WAITING_STATUS


def test_runner_real_error_stays_error(monkeypatch, tmp_path):
    res = types.SimpleNamespace(ok=False, error="Compilation Error", log_tail="boom")
    status, calls = _run(monkeypatch, tmp_path, res)
    assert status.state == "error"
    assert calls["notify"] == []

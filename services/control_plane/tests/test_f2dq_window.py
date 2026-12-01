from datetime import date

import pytest
from fastapi import HTTPException

from app.f2dq_engine.generate import MAX_WINDOW_DAYS, WindowError, resolve_window
from app.routers.f2dq import GenerateWindowBody

TODAY = date(2026, 11, 22)


def test_default_is_current_month() -> None:
    assert resolve_window(None, None, today=TODAY) == ("2026-11-01", "2026-11-22")


def test_first_day_of_month_is_single_day_window() -> None:
    assert resolve_window(None, None, today=date(2026, 12, 1)) == ("2026-12-01", "2026-12-01")


def test_only_end_date_uses_that_month() -> None:
    assert resolve_window(None, "2026-03-15", today=TODAY) == ("2026-03-01", "2026-03-15")


def test_only_start_date_is_capped() -> None:
    start, end = resolve_window("2026-01-01", None, today=TODAY)
    assert start == "2026-01-01"
    assert (date.fromisoformat(end) - date.fromisoformat(start)).days + 1 == MAX_WINDOW_DAYS


def test_older_range_within_max_is_allowed() -> None:
    assert resolve_window("2025-01-01", "2025-03-31", today=TODAY) == ("2025-01-01", "2025-03-31")


@pytest.mark.parametrize(
    ("start", "end"),
    [("2010-01-01", "2099-12-31"), ("2026-01-01", "2026-11-22"), ("2026-11-10", "2026-11-01"), ("nope", None)],
)
def test_invalid_or_too_wide_windows_raise(start, end) -> None:
    with pytest.raises(WindowError):
        resolve_window(start, end, today=TODAY)


def test_api_body_rejects_wide_window_with_422() -> None:
    with pytest.raises(HTTPException) as exc:
        GenerateWindowBody(start_date="2010-01-01", end_date="2099-12-31").resolved()
    assert exc.value.status_code == 422
    assert "maximum" in exc.value.detail


def test_api_body_defaults() -> None:
    w = GenerateWindowBody().resolved()
    assert w["interval"] == "days:1"
    assert w["start_date"] and w["end_date"]


def test_export_end_includes_the_last_day() -> None:
    from app.f2dq_engine.generate import export_end_date

    assert export_end_date("2026-11-29") == "2026-11-30"
    assert export_end_date("2026-11-30") == "2026-12-01"
    assert export_end_date("2026-12-31") == "2027-01-01"


def test_export_macros_get_the_next_day_and_metadata_keeps_the_report_day() -> None:
    import inspect

    from app.f2dq_engine import generate as g

    src = inspect.getsource(g)
    assert src.count('"end_date": _export_end,') == 4
    assert '"end_date": _resolved_end,' in src

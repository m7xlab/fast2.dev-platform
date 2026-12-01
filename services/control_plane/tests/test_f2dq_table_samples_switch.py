"""Per-project admin switch for Data Quality table samples."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.deps import Principal
from app.routers import f2dq as router

ADMIN = Principal(sub="admin-sub", username="administrator", realm_roles=["Admin"])


class _Registry:
    def __init__(self, project_path: Path, enabled: bool = True) -> None:
        self.enabled = enabled
        self.project_path = project_path
        self.updates: list[dict[str, Any]] = []

    async def table_samples_enabled(self, name: str) -> bool:
        return self.enabled

    async def update_settings(self, name: str, **kwargs: Any) -> Any:
        self.updates.append(kwargs)
        if kwargs.get("table_samples_enabled") is not None:
            self.enabled = kwargs["table_samples_enabled"]
        return SimpleNamespace(
            cron="0 6 * * *", schedule_enabled=True, table_samples_enabled=self.enabled, path=str(self.project_path)
        )


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    project = tmp_path / "projects" / "p"
    reports = tmp_path / "reports" / "p"
    for directory in (project / "target" / "f2dq", reports):
        directory.mkdir(parents=True)
        (directory / "table_samples.json").write_text(json.dumps([{"table_name": "t", "sample_data": "[{\"a\": 1}]"}]))
    registry = _Registry(project)
    invalidated: list[str] = []
    rescheduled: list[Any] = []

    async def _reschedule(*args: Any, **kwargs: Any) -> dict[str, Any]:
        rescheduled.append((args, kwargs))
        return {"state": "ok"}

    async def _cached(name: str, filename: str, **_kw: Any) -> Any:
        return {"served": filename}

    monkeypatch.setattr(router, "get_registry", lambda: registry)
    monkeypatch.setattr(router, "reports_dir", lambda name: reports)
    monkeypatch.setattr(router, "reschedule_job", _reschedule)
    monkeypatch.setattr(router, "_cached_report_payload_async", _cached)
    monkeypatch.setattr(router, "_get_cache", lambda: SimpleNamespace(invalidate_project=invalidated.append))
    return SimpleNamespace(
        registry=registry, project=project, reports=reports, invalidated=invalidated, rescheduled=rescheduled
    )


def test_disabling_removes_stored_samples_and_reports_state(setup) -> None:
    out = asyncio.run(router.patch_settings("p", {"table_samples_enabled": False}, _p=ADMIN))
    assert out["table_samples_enabled"] is False
    assert setup.registry.updates == [{"cron": None, "enabled": None, "table_samples_enabled": False}]
    for path in (setup.reports, setup.project / "target" / "f2dq"):
        assert json.loads((path / "table_samples.json").read_text()) == {"samples": []}
    assert setup.invalidated == ["p"]
    assert setup.rescheduled == [] and out["scheduler"] == {"state": "unchanged"}


def test_enabling_keeps_files_and_invalidates_cache(setup) -> None:
    setup.registry.enabled = False
    out = asyncio.run(router.patch_settings("p", {"table_samples_enabled": True}, _p=ADMIN))
    assert out["table_samples_enabled"] is True
    assert json.loads((setup.reports / "table_samples.json").read_text())[0]["table_name"] == "t"
    assert setup.invalidated == ["p"]


def test_switch_must_be_boolean(setup) -> None:
    with pytest.raises(Exception) as err:
        asyncio.run(router.patch_settings("p", {"table_samples_enabled": "no"}, _p=ADMIN))
    assert getattr(err.value, "status_code", None) == 400
    assert setup.registry.updates == []


@pytest.mark.parametrize("endpoint", [router.get_samples, router.get_table_samples])
def test_samples_endpoints_follow_the_switch(setup, endpoint) -> None:
    assert asyncio.run(endpoint("p", _p=ADMIN)) == {"served": "table_samples.json"}
    setup.registry.enabled = False
    response = asyncio.run(endpoint("p", _p=ADMIN))
    assert json.loads(response.body) == {"samples": [], "disabled": True, "message": "Disabled by Administrator"}


def test_settings_endpoint_is_admin_only() -> None:
    import inspect

    from app.security.dependencies import require_admin

    assert inspect.signature(router.patch_settings).parameters["_p"].default.dependency is require_admin

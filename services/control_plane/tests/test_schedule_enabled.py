"""Schedule switch (``schedule_enabled``) — end-to-end gate (f2dq only).

f2dc scheduling was REMOVED (product decision — the catalog refreshes on
every CI sync + manual "Run now"): ``PATCH /api/f2dc/.../settings``
answers 410 and ``app/services/catalog/scheduler.py`` only purges legacy
cron jobs at boot. The f2dq gates below still have to hold in three places:

1. **Persistence** — ``PATCH /projects/<name>/settings {enabled:false}``
   writes ``schedule_enabled`` and NEVER touches the enrollment flag
   (``enabled``, owned by the filesystem sync) — a schedule-disabled
   project stays listed.
2. **Scheduler consults it** — ``install_cron_jobs`` /
   ``reschedule_job`` remove the APScheduler job for a
   ``schedule_enabled=False`` row and re-install it (with the row's
   cron) when the schedule is switched back on.
3. **Validation before persist** — an invalid cron expression is
   rejected with a 400 and never reaches the DB row.
"""
from __future__ import annotations

from typing import Any, Iterator

import pytest

from app.deps import Principal

ADMIN = Principal(sub="admin-sub", username="administrator", realm_roles=["Admin"])


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeJob:
    def __init__(self) -> None:
        self.removed = False
        self.trigger: Any = None

    def remove(self) -> None:
        self.removed = True

    def reschedule(self, *, trigger: Any) -> None:
        self.trigger = trigger


class _FakeScheduler:
    """Minimal APScheduler stand-in (get_job / add_job / job.remove)."""

    def __init__(self, jobs: dict[str, _FakeJob] | None = None) -> None:
        self.jobs: dict[str, _FakeJob] = dict(jobs or {})
        self.added: list[str] = []

    def get_job(self, job_id: str) -> _FakeJob | None:
        return self.jobs.get(job_id)

    def get_jobs(self) -> list[_FakeJob]:
        out = []
        for job_id, job in self.jobs.items():
            job.id = job_id
            out.append(job)
        return out

    def add_job(self, _fn: Any, *, trigger: Any, id: str, **_kw: Any) -> None:
        job = _FakeJob()
        job.trigger = trigger
        self.jobs[id] = job
        self.added.append(id)


class _RowsResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> "_RowsResult":
        return self

    def all(self) -> list[Any]:
        return self._rows

    def scalar_one_or_none(self) -> Any:
        if len(self._rows) > 1:
            raise AssertionError("multiple rows returned in fake session")
        return self._rows[0] if self._rows else None


class _FakeAsyncSession:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows
        self.committed = False

    async def __aenter__(self) -> "_FakeAsyncSession":
        return self

    async def __aexit__(self, *_a: Any) -> bool:
        return False

    async def execute(self, _q: Any) -> _RowsResult:
        return _RowsResult(self._rows)

    async def commit(self) -> None:
        self.committed = True

    async def refresh(self, _obj: Any) -> None:
        return None


def _session_factory(rows: list[Any]) -> Any:
    def _factory() -> _FakeAsyncSession:  # used as ``async with SessionLocal()``
        return _FakeAsyncSession(rows)

    return _factory


def _quality_row(**overrides: Any) -> Any:
    from app.models.quality import QualityProject

    kwargs: dict[str, Any] = {
        "name": "demo",
        "path": "/data/projects/demo",
        "last_status": "never",
        "cron": "0 6 * * *",
        "enabled": True,
        "schedule_enabled": True,
    }
    kwargs.update(overrides)
    return QualityProject(**kwargs)


# ---------------------------------------------------------------------------
# install_cron_jobs respects the flag
# ---------------------------------------------------------------------------


def test_quality_install_removes_job_for_disabled_schedule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.services.quality.scheduler as sched

    job_id = "f2dq-regen:demo"
    fake = _FakeScheduler({job_id: _FakeJob()})
    monkeypatch.setattr(sched, "get_scheduler", lambda: fake)
    monkeypatch.setattr(sched, "SessionLocal", _session_factory([_quality_row(schedule_enabled=False)]))
    monkeypatch.setattr(sched, "is_data_quality_enrolled", lambda _p: True)

    import asyncio

    stats = asyncio.run(sched.install_cron_jobs())
    assert stats["removed"] == 1
    assert fake.jobs[job_id].removed is True
    assert not fake.added


def test_quality_install_adds_job_for_enabled_schedule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    import app.services.quality.scheduler as sched

    fake = _FakeScheduler()
    monkeypatch.setattr(sched, "get_scheduler", lambda: fake)
    monkeypatch.setattr(sched, "SessionLocal", _session_factory([_quality_row()]))
    monkeypatch.setattr(sched, "is_data_quality_enrolled", lambda _p: True)

    stats = asyncio.run(sched.install_cron_jobs())
    assert stats["added"] == 1
    assert fake.added == ["f2dq-regen:demo"]


def test_catalog_purge_removes_stale_jobs_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Boot cleanup drops leftover ``f2dc-regen:*`` jobs, never f2dq's."""
    import app.services.catalog.scheduler as sched

    stale = _FakeJob()
    keep = _FakeJob()
    fake = _FakeScheduler({"f2dc-regen:demo": stale, "f2dq-regen:demo": keep})
    monkeypatch.setattr(sched, "get_scheduler", lambda: fake)

    stats = sched.purge_cron_jobs()
    assert stats == {"removed": 1}
    assert stale.removed is True
    assert keep.removed is False


# ---------------------------------------------------------------------------
# reschedule_job (the PATCH /settings path) reconciles against the row
# ---------------------------------------------------------------------------


def test_quality_reschedule_disable_removes_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    import app.services.quality.scheduler as sched

    job_id = "f2dq-regen:demo"
    fake = _FakeScheduler({job_id: _FakeJob()})
    monkeypatch.setattr(sched, "get_scheduler", lambda: fake)
    monkeypatch.setattr(sched, "SessionLocal", _session_factory([_quality_row()]))

    out = asyncio.run(
        sched.reschedule_job("demo", enabled=False)
    )
    assert out["state"] == "removed"
    assert fake.jobs[job_id].removed is True


def test_quality_reschedule_enable_reinstates_row_cron(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Switching the schedule back on re-adds the job with the row cron."""
    import asyncio

    import app.services.quality.scheduler as sched

    fake = _FakeScheduler()
    monkeypatch.setattr(sched, "get_scheduler", lambda: fake)
    monkeypatch.setattr(
        sched, "SessionLocal", _session_factory([_quality_row(schedule_enabled=True)])
    )

    out = asyncio.run(sched.reschedule_job("demo", enabled=True))
    assert out["state"] == "added"
    assert out["cron"] == "0 6 * * *"
    assert fake.added == ["f2dq-regen:demo"]


def test_quality_reschedule_never_adds_for_disabled_schedule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Editing the cron of a schedule-disabled project must not (re)arm it."""
    import asyncio

    import app.services.quality.scheduler as sched

    job_id = "f2dq-regen:demo"
    fake = _FakeScheduler({job_id: _FakeJob()})
    monkeypatch.setattr(sched, "get_scheduler", lambda: fake)
    monkeypatch.setattr(
        sched, "SessionLocal", _session_factory([_quality_row(schedule_enabled=False)])
    )

    out = asyncio.run(
        sched.reschedule_job("demo", cron="0 7 * * *", enabled=None)
    )
    assert out["state"] == "removed"
    assert fake.jobs[job_id].removed is True
    assert not fake.added


def test_f2dc_patch_settings_is_retired_410(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """f2dc has no schedule — PATCH /settings must 410 and persist nothing."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import app.routers.f2dc as f2dc_router

    class _NoPersist:
        def __getattr__(self, _name: str) -> Any:  # any registry call is a bug
            raise AssertionError("f2dc PATCH /settings must not touch the registry")

    monkeypatch.setattr(f2dc_router, "get_registry", lambda: _NoPersist())

    from app.security.keycloak import get_current_principal

    app = FastAPI()
    app.include_router(f2dc_router.router)
    app.dependency_overrides[get_current_principal] = lambda: ADMIN

    r = TestClient(app).patch(
        "/api/f2dc/projects/demo/settings", json={"cron": "0 5 * * *"}
    )
    assert r.status_code == 410
    assert "ci" in r.json()["detail"].lower()


# ---------------------------------------------------------------------------
# Registry persistence: schedule switch ≠ enrollment flag
# ---------------------------------------------------------------------------


def test_quality_update_settings_writes_schedule_flag_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    import app.services.quality.registry as reg

    row = _quality_row()
    monkeypatch.setattr(reg, "SessionLocal", _session_factory([row]))

    out = asyncio.run(
        reg.get_registry().update_settings("demo", enabled=False)
    )
    assert out is row
    assert row.schedule_enabled is False
    assert row.enabled is True  # enrollment untouched → project stays listed


# ---------------------------------------------------------------------------
# Router: invalid cron never reaches the DB row
# ---------------------------------------------------------------------------


def test_f2dq_patch_settings_rejects_invalid_cron_before_persist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import app.routers.f2dq as f2dq_router

    calls: list[tuple[Any, ...]] = []

    class _StubRegistry:
        async def update_settings(
            self, name: str, *, cron: str | None = None, enabled: bool | None = None,
            table_samples_enabled: bool | None = None,
        ) -> Any:
            calls.append((name, cron, enabled))
            from types import SimpleNamespace

            return SimpleNamespace(name=name, cron=cron, schedule_enabled=True, table_samples_enabled=True)

    monkeypatch.setattr(f2dq_router, "get_registry", lambda: _StubRegistry())

    async def _no_sched(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return {"state": "noop"}

    monkeypatch.setattr(f2dq_router, "reschedule_job", _no_sched)

    from app.security.keycloak import get_current_principal

    app = FastAPI()
    app.include_router(f2dq_router.router)
    app.dependency_overrides[get_current_principal] = lambda: ADMIN

    r = TestClient(app).patch(
        "/api/f2dq/projects/demo/settings", json={"cron": "totally invalid"}
    )
    assert r.status_code == 400
    assert "cron" in r.json()["detail"].lower()
    assert calls == []  # nothing was persisted


def test_f2dq_patch_settings_persists_and_disables_schedule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from types import SimpleNamespace

    import app.routers.f2dq as f2dq_router

    calls: list[tuple[Any, ...]] = []

    class _StubRegistry:
        async def update_settings(
            self, name: str, *, cron: str | None = None, enabled: bool | None = None,
            table_samples_enabled: bool | None = None,
        ) -> Any:
            calls.append((name, cron, enabled))
            return SimpleNamespace(
                name=name,
                cron=cron or "0 6 * * *",
                schedule_enabled=True if enabled is None else enabled,
                table_samples_enabled=True,
            )

    monkeypatch.setattr(f2dq_router, "get_registry", lambda: _StubRegistry())

    sched_calls: list[tuple[Any, ...]] = []

    async def _sched(name: str, *, cron: str | None = None, enabled: bool | None = None) -> dict[str, Any]:
        sched_calls.append((name, cron, enabled))
        return {"state": "removed" if enabled is False else "added"}

    monkeypatch.setattr(f2dq_router, "reschedule_job", _sched)

    from app.security.keycloak import get_current_principal

    app = FastAPI()
    app.include_router(f2dq_router.router)
    app.dependency_overrides[get_current_principal] = lambda: ADMIN
    client = TestClient(app)

    r = client.patch("/api/f2dq/projects/demo/settings", json={"enabled": False})
    assert r.status_code == 200
    body = r.json()
    assert body["schedule_enabled"] is False
    assert body["enabled"] is False
    assert body["scheduler"]["state"] == "removed"
    assert calls == [("demo", None, False)]
    assert sched_calls == [("demo", None, False)]

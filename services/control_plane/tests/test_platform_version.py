"""Admin → platform version: installed release compared with GitHub releases."""
from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.routers import admin
from app.security.keycloak import Principal, get_current_principal
from app.services import platform_version as pv

ADMIN = Principal(sub="admin-sub", username="administrator", realm_roles=["admin"])
ENGINEER = Principal(sub="user-sub", username="engineer", group_paths=["Data Platform Services/Data_Platform"])
NOW = datetime(2026, 12, 23, tzinfo=timezone.utc)

SECURITY_BODY = """## [1.5.7](https://example/compare) (2026-12-21)


### Bug Fixes

* **installer:** Keycloak-only upgrades no longer fail ([#76](x)) ([8083c96](y))
* **security:** update third-party images with published security fixes ([#78](x)) ([edeaa2c](y))
"""
FEATURE_BODY = """## [1.6.0](https://example/compare) (2026-12-23)


### Features

* **security:** send sign-ins and access logs to Loki ([#82](x)) ([8b28b93](y))
"""


def _release(tag: str, published: str, body: str = "", **extra) -> dict:
    return {
        "tag_name": tag,
        "html_url": f"https://github.com/m7xlab/fast2.dev-platform/releases/tag/{tag}",
        "published_at": published,
        "body": body,
        "draft": False,
        "prerelease": False,
        **extra,
    }


PAYLOAD = [
    _release("modeling-code-server-v1.3.0", "2026-12-23T12:49:35Z"),
    _release("v1.6.0", "2026-12-23T12:49:34Z", FEATURE_BODY),
    _release("v1.5.8", "2026-12-21T21:51:42Z"),
    _release("v1.5.7", "2026-12-21T20:39:00Z", SECURITY_BODY),
    _release("v1.5.6", "2026-12-21T09:49:57Z"),
    _release("v1.7.0-rc.1", "2026-12-23T13:00:00Z", prerelease=True),
    _release("v9.9.9", "2026-12-23T13:00:00Z", draft=True),
]


def _status(installed: str) -> dict:
    return pv.evaluate(installed, pv.parse_releases(PAYLOAD), NOW)


def test_component_drafts_and_prereleases_are_ignored():
    tags = [r.tag for r in pv.parse_releases(PAYLOAD)]
    assert tags == ["v1.6.0", "v1.5.8", "v1.5.7", "v1.5.6"]


def test_only_security_bug_fixes_mark_a_release():
    assert pv.has_security_fix(SECURITY_BODY) is True
    assert pv.has_security_fix(FEATURE_BODY) is False


def test_up_to_date():
    s = _status("1.6.0")
    assert s["level"] == "current" and s["behind"] == 0 and s["latest"] == "1.6.0"


def test_one_release_behind_is_an_update():
    s = _status("1.5.8")
    assert s["level"] == "update" and s["behind"] == 1 and s["security"] is False


def test_missed_security_fix_is_flagged():
    s = _status("v1.5.6")
    assert s["level"] == "security" and s["behind"] == 3 and s["security"] is True


def test_three_releases_behind_is_outdated():
    payload = [
        _release("v2.0.3", "2026-12-20T00:00:00Z"),
        _release("v2.0.2", "2026-12-15T00:00:00Z"),
        _release("v2.0.1", "2026-12-10T00:00:00Z"),
        _release("v2.0.0", "2026-12-01T00:00:00Z"),
    ]
    s = pv.evaluate("2.0.0", pv.parse_releases(payload), NOW)
    assert s["level"] == "outdated" and s["behind"] == 3


def test_ninety_days_behind_is_outdated():
    payload = [_release("v2.0.1", "2026-09-01T00:00:00Z"), _release("v2.0.0", "2026-08-01T00:00:00Z")]
    assert pv.evaluate("2.0.0", pv.parse_releases(payload), NOW)["level"] == "outdated"


def test_unknown_installed_version():
    s = _status("")
    assert s["level"] == "unknown" and s["installed"] is None and s["latest"] == "1.6.0"


@pytest.fixture
def client_for(monkeypatch):
    pv.reset_cache()
    monkeypatch.setattr(settings, "platform_version", "1.5.8")
    monkeypatch.setattr(settings, "version_check_enabled", True)

    def make(principal: Principal) -> TestClient:
        app = FastAPI()
        app.include_router(admin.router)
        app.dependency_overrides[get_current_principal] = lambda: principal
        return TestClient(app)

    yield make
    pv.reset_cache()


def test_endpoint_reports_update_and_caches(client_for, monkeypatch):
    calls = []

    async def fake_fetch():
        calls.append(1)
        return pv.parse_releases(PAYLOAD)

    monkeypatch.setattr(pv, "_fetch_releases", fake_fetch)
    client = client_for(ADMIN)
    body = client.get("/api/admin/platform-version").json()
    client.get("/api/admin/platform-version")
    assert body["installed"] == "1.5.8" and body["latest"] == "1.6.0"
    assert body["level"] == "update" and body["error"] is None and body["checked_at"]
    assert len(calls) == 1


def test_endpoint_survives_github_outage(client_for, monkeypatch):
    async def failing_fetch():
        raise httpx.ConnectError("down")

    monkeypatch.setattr(pv, "_fetch_releases", failing_fetch)
    body = client_for(ADMIN).get("/api/admin/platform-version").json()
    assert body["installed"] == "1.5.8" and body["latest"] is None
    assert body["error"] and body["level"] == "unknown"


def test_check_can_be_switched_off(client_for, monkeypatch):
    async def must_not_fetch():
        raise AssertionError("fetched while disabled")

    monkeypatch.setattr(settings, "version_check_enabled", False)
    monkeypatch.setattr(pv, "_fetch_releases", must_not_fetch)
    body = client_for(ADMIN).get("/api/admin/platform-version").json()
    assert body["check_enabled"] is False and body["installed"] == "1.5.8"


def test_engineers_cannot_see_it(client_for):
    assert client_for(ENGINEER).get("/api/admin/platform-version").status_code == 403

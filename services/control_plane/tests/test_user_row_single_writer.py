"""Regression: a request must never write the same ``users`` row from two sessions.

``current_user`` used to stamp ``last_login_at`` on every request and leave the
row lock open in the request session, while ``PATCH /api/profile`` updated the
same row from a second session and waited on that lock forever, after which
every authenticated request queued behind it.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import app.db as app_db
from app.models.user import User
from app.routers import profile
from app.security import dependencies
from app.security.keycloak import Principal


class _Result:
    def __init__(self, row):
        self._row = row

    def scalar_one_or_none(self):
        return self._row


class FakeSession:
    """Records writes; ``dirty`` mimics an open transaction holding a row lock."""

    def __init__(self, row: User | None):
        self.row = row
        self.commits = 0
        self.added: list[User] = []
        self.dirty = False

    async def execute(self, _stmt):
        return _Result(self.row)

    def add(self, obj):
        self.added.append(obj)
        self.dirty = True

    async def flush(self):
        self.dirty = True

    async def commit(self):
        self.commits += 1
        self.dirty = False

    async def refresh(self, _obj):
        return None


def _user(last_seen: datetime | None) -> User:
    return User(
        id=7, keycloak_sub="sub-1", email="u@example.com", preferred_username="tester",
        preferences={"tone": "dusk"}, last_login_at=last_seen,
    )


PRINCIPAL = Principal(sub="sub-1", username="tester")


def test_recent_user_is_not_written_at_all():
    seen = datetime.now(timezone.utc) - timedelta(seconds=30)
    db = FakeSession(_user(seen))
    user = asyncio.run(dependencies._current_user_impl(principal=PRINCIPAL, db=db))
    assert user.last_login_at == seen
    assert db.commits == 0 and db.dirty is False


def test_stale_last_seen_is_committed_before_the_handler_runs():
    db = FakeSession(_user(datetime.now(timezone.utc) - timedelta(hours=1)))
    user = asyncio.run(dependencies._current_user_impl(principal=PRINCIPAL, db=db))
    assert datetime.now(timezone.utc) - user.last_login_at < timedelta(seconds=5)
    assert db.commits == 1 and db.dirty is False


def test_first_login_row_is_committed_before_the_handler_runs():
    db = FakeSession(None)
    user = asyncio.run(dependencies._current_user_impl(principal=PRINCIPAL, db=db))
    assert db.added == [user]
    assert db.commits == 1 and db.dirty is False


def test_naive_timestamps_are_treated_as_utc():
    db = FakeSession(_user(datetime.utcnow() - timedelta(seconds=30)))
    asyncio.run(dependencies._current_user_impl(principal=PRINCIPAL, db=db))
    assert db.commits == 0


def test_profile_update_uses_the_request_session_only(monkeypatch):
    def _no_second_session(*_a, **_k):
        raise AssertionError("PATCH /api/profile must not open a second database session")

    monkeypatch.setattr(app_db, "SessionLocal", _no_second_session)
    db = FakeSession(_user(datetime.now(timezone.utc)))
    result = asyncio.run(profile.update_preferences({"tone": "ocean", "first_name": "Ada"}, user=db.row, db=db))
    assert result["status"] == "ok" and result["tone"] == "ocean"
    assert db.row.preferences == {"tone": "ocean", "first_name": "Ada"}
    assert db.row.first_name == "Ada"
    assert db.commits == 1 and db.dirty is False

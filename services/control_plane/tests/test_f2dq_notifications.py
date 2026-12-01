"""Data Quality notifications: config API auth, secret masking, dedup and trigger."""
from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.db import get_db
from app.models.f2dq_notifications import F2dqNotificationSettings
from app.routers import f2dq_notifications as router_mod
from app.security.keycloak import Principal, get_current_principal
from app.services.quality import notifications as svc

ADMIN = Principal(sub="admin-sub", username="administrator", realm_roles=["admin"])
DQ_USER = Principal(
    sub="user-sub",
    username="analyst",
    realm_roles=["user"],
    group_paths=["Data Platform Services/Data_Quality"],
)
WEBHOOK = "https://hooks.slack.com/services/T000/B000/supersecrettoken9876"

ALERTS = [
    {"type": "anomaly", "model": '"db"."orders"', "message": "row_count dropped 40%", "time_window_end": "2026-11-20 06:00:00"},
    {"type": "schema_change", "model": "db.customers", "message": "column email added", "time_window_end": "2026-11-20 06:00:00"},
    {"type": "test", "model": "db.orders", "message": "not_null_orders_id failed", "time_window_end": "2026-11-20 06:00:00"},
]


class _AsyncSession:
    def __init__(self) -> None:
        self.rows: dict[int, Any] = {}

    async def get(self, _model, key, **_kw):
        return self.rows.get(key)

    def add(self, obj) -> None:
        self.rows[obj.id] = obj

    async def commit(self) -> None:
        return None


@pytest.fixture
def api(monkeypatch):
    session = _AsyncSession()
    sent: list[tuple[str, Any]] = []
    monkeypatch.setattr(svc, "send_webhook", lambda url, payload: sent.append((url, payload)))
    monkeypatch.setattr(svc, "send_email", lambda to, subj, body, smtp: sent.append((list(to), subj)))
    for name in ("smtp_host", "SMTP_HOST", "MAIL_SERVER"):
        monkeypatch.delenv(name, raising=False)

    def _make(principal: Principal | None) -> TestClient:
        app = FastAPI()
        app.include_router(router_mod.router)

        async def _db():
            yield session

        app.dependency_overrides[get_db] = _db
        if principal is None:
            def _anon():
                raise HTTPException(status_code=401, detail="Not authenticated")

            app.dependency_overrides[get_current_principal] = _anon
        else:
            app.dependency_overrides[get_current_principal] = lambda: principal
        return TestClient(app)

    _make.session = session  # type: ignore[attr-defined]
    _make.sent = sent  # type: ignore[attr-defined]
    return _make


def _payload(**webhook) -> dict:
    return {
        "webhook": {"enabled": True, "url": WEBHOOK, "events": ["anomaly", "test"], **webhook},
        "email": {"enabled": False, "recipients": ["ops@example.com"], "events": ["schema_change"]},
    }


def test_non_admin_cannot_read_or_change(api):
    assert api(None).get("/api/f2dq/notifications").status_code == 401
    c = api(DQ_USER)
    assert c.get("/api/f2dq/notifications").status_code == 403
    assert c.put("/api/f2dq/notifications", json=_payload()).status_code == 403
    assert c.post("/api/f2dq/notifications/test", json={"channel": "webhook"}).status_code == 403


def test_admin_defaults(api):
    body = api(ADMIN).get("/api/f2dq/notifications").json()
    assert body["webhook"]["enabled"] is False
    assert body["webhook"]["url_configured"] is False
    assert body["smtp"]["configured"] is False
    assert {e["key"] for e in body["event_types"]} == {"anomaly", "schema_change", "test"}


def test_webhook_url_is_encrypted_and_masked(api):
    c = api(ADMIN)
    saved = c.put("/api/f2dq/notifications", json=_payload())
    assert saved.status_code == 200
    raw = saved.text + c.get("/api/f2dq/notifications").text
    assert "supersecrettoken" not in raw
    assert WEBHOOK not in raw
    data = saved.json()
    assert data["webhook"]["url_configured"] is True
    assert data["webhook"]["url_masked"] == "https://hooks.slack.com/••••9876"
    assert data["updated_by"] == "administrator"

    row = api.session.rows[1]
    assert row.webhook_url_encrypted and WEBHOOK not in row.webhook_url_encrypted
    assert svc.decrypt_secret(row.webhook_url_encrypted) == WEBHOOK

    kept = c.put("/api/f2dq/notifications", json=_payload(url=None)).json()
    assert kept["webhook"]["url_configured"] is True
    assert svc.decrypt_secret(api.session.rows[1].webhook_url_encrypted) == WEBHOOK

    cleared = c.put("/api/f2dq/notifications", json=_payload(enabled=False, url=None, clear_url=True)).json()
    assert cleared["webhook"]["url_configured"] is False


def test_validation(api):
    c = api(ADMIN)
    assert c.put("/api/f2dq/notifications", json=_payload(url="ftp://x")).status_code == 422
    assert c.put("/api/f2dq/notifications", json=_payload(url=None)).status_code == 422
    bad_email = _payload()
    bad_email["email"]["recipients"] = ["not-an-email"]
    assert c.put("/api/f2dq/notifications", json=bad_email).status_code == 422


def test_send_test_notifications(api, monkeypatch):
    c = api(ADMIN)
    c.put("/api/f2dq/notifications", json=_payload())
    r = c.post("/api/f2dq/notifications/test", json={"channel": "webhook"})
    assert r.status_code == 200
    url, payload = api.sent[-1]
    assert url == WEBHOOK
    assert payload["event"] == "f2dq.test" and payload["text"] and payload["blocks"]

    assert c.post("/api/f2dq/notifications/test", json={"channel": "email"}).status_code == 400
    monkeypatch.setenv("smtp_host", "smtp.example.com")
    monkeypatch.setenv("smtp_port", "587")
    assert c.post("/api/f2dq/notifications/test", json={"channel": "email"}).status_code == 200
    assert api.sent[-1][0] == ["ops@example.com"]

    def _boom(url, payload):
        raise svc.DeliveryError("webhook returned HTTP 404")

    monkeypatch.setattr(svc, "send_webhook", _boom)
    r = c.post("/api/f2dq/notifications/test", json={"channel": "webhook"})
    assert r.status_code == 502 and "supersecret" not in r.text


def test_mask_url():
    assert svc.mask_url(None) is None
    assert svc.mask_url("https://example.com/hook/abcdef") == "https://example.com/••••cdef"
    assert "secret" not in svc.mask_url("https://user:secret@example.com/x/12345678")


def test_extract_alerts_shapes():
    flat = svc.extract_alerts(ALERTS)
    assert [a["type"] for a in flat] == ["anomaly", "schema_change", "test"]
    assert flat[0]["model"] == "db.orders"
    keyed = svc.extract_alerts({"anomaly": [ALERTS[0]], "schema_change": [ALERTS[1]]})
    assert len(keyed) == 2
    wrapped = svc.extract_alerts({"alerts": ALERTS, "version": "x"})
    assert len(wrapped) == 3
    assert svc.extract_alerts(None) == []


def test_payload_content():
    alerts = svc.extract_alerts(ALERTS)
    payload = svc.build_webhook_payload("sales", alerts)
    text = str(payload)
    for needle in ("sales", "db.orders", "row_count dropped 40%", "2026-11-20 06:00:00", "/f2dq/sales", "Schema change"):
        assert needle in text
    subject, body = svc.build_email("sales", alerts)
    assert "sales" in subject and "/f2dq/sales" in body and "not_null_orders_id failed" in body


# --- trigger + dedup --------------------------------------------------------

class _SyncSession:
    def __init__(self, cfg):
        self.cfg = cfg

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, _model, _key):
        return self.cfg


@pytest.fixture
def ledger(monkeypatch):
    store: set[tuple[str, str, str]] = set()
    monkeypatch.setattr(
        svc,
        "load_sent_keys",
        lambda s, project, channel, keys: {k for k in keys if (project, channel, k) in store},
    )
    monkeypatch.setattr(
        svc,
        "record_sent_keys",
        lambda s, project, channel, keys: store.update((project, channel, k) for k in keys),
    )
    return store


def _cfg(**kw):
    cfg = F2dqNotificationSettings(
        id=1,
        webhook_enabled=True,
        webhook_url_encrypted=svc.encrypt_secret(WEBHOOK),
        webhook_events=["anomaly", "test"],
        email_enabled=True,
        email_recipients=["ops@example.com"],
        email_events=["schema_change"],
    )
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


def test_notify_dedups_across_syncs(monkeypatch, ledger):
    hooks: list[dict] = []
    mails: list[str] = []
    monkeypatch.setattr(svc, "send_webhook", lambda url, payload: hooks.append(payload))
    monkeypatch.setattr(svc, "send_email", lambda to, subj, body, smtp: mails.append(subj))
    monkeypatch.setenv("smtp_host", "smtp.example.com")
    factory = lambda: _SyncSession(_cfg())  # noqa: E731

    first = svc.notify_new_alerts("sales", factory, alerts_doc=ALERTS)
    assert first == {"webhook": 2, "email": 1}
    assert len(hooks[0]["alerts"]) == 2
    assert {a["type"] for a in hooks[0]["alerts"]} == {"anomaly", "test"}

    second = svc.notify_new_alerts("sales", factory, alerts_doc=ALERTS)
    assert second == {}
    assert len(hooks) == 1 and len(mails) == 1

    newer = ALERTS + [{"type": "anomaly", "model": "db.orders", "message": "freshness late", "time_window_end": "2026-11-21 06:00:00"}]
    third = svc.notify_new_alerts("sales", factory, alerts_doc=newer)
    assert third == {"webhook": 1}
    assert hooks[-1]["alerts"][0]["message"] == "freshness late"

    other = svc.notify_new_alerts("finance", factory, alerts_doc=ALERTS)
    assert other == {"webhook": 2, "email": 1}


def test_failed_delivery_is_retried_and_never_raises(monkeypatch, ledger):
    def _boom(url, payload):
        raise RuntimeError("network down")

    monkeypatch.setattr(svc, "send_webhook", _boom)
    factory = lambda: _SyncSession(_cfg(email_enabled=False))  # noqa: E731
    assert svc.notify_new_alerts("sales", factory, alerts_doc=ALERTS) == {}
    assert not ledger

    sent: list[dict] = []
    monkeypatch.setattr(svc, "send_webhook", lambda url, payload: sent.append(payload))
    assert svc.notify_new_alerts("sales", factory, alerts_doc=ALERTS) == {"webhook": 2}

    def _broken_factory():
        raise RuntimeError("db down")

    assert svc.notify_new_alerts("sales", _broken_factory, alerts_doc=ALERTS) == {}


def test_disabled_channels_send_nothing(monkeypatch, ledger):
    calls: list[Any] = []
    monkeypatch.setattr(svc, "send_webhook", lambda *a: calls.append(a))
    monkeypatch.setattr(svc, "send_email", lambda *a: calls.append(a))
    factory = lambda: _SyncSession(_cfg(webhook_enabled=False, email_enabled=False))  # noqa: E731
    assert svc.notify_new_alerts("sales", factory, alerts_doc=ALERTS) == {}
    assert svc.notify_new_alerts("sales", lambda: _SyncSession(None), alerts_doc=ALERTS) == {}
    assert calls == []


def test_runner_triggers_notifications_after_success(monkeypatch):
    from app.services.quality import runner as runner_mod

    called: list[str] = []
    monkeypatch.setattr(runner_mod, "_get_sync_session_factory", lambda: object())
    monkeypatch.setattr(svc, "notify_new_alerts", lambda name, factory: called.append(name) or {})
    runner_mod.RegenerationRunner._notify_new_alerts(object(), "sales")  # type: ignore[arg-type]
    assert called == ["sales"]

    def _boom(name, factory):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(svc, "notify_new_alerts", _boom)
    runner_mod.RegenerationRunner._notify_new_alerts(object(), "sales")  # type: ignore[arg-type]


def test_runner_success_path_calls_notify():
    import inspect

    from app.services.quality import runner as runner_mod

    src = inspect.getsource(runner_mod.RegenerationRunner._run_blocking)
    assert src.index("self._db_update_metrics(name)") < src.index("self._notify_new_alerts(name)")
    assert src.index("self._notify_new_alerts(name)") < src.index('status="success"')

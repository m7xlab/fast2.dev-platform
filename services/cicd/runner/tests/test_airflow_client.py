import json
from unittest import mock

import pytest

from fast2dev_ci.airflow.client import Airflow
from fast2dev_ci.util import CIError


class Resp:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


def client(token_status=200, version=None, monkeypatch=None):
    with mock.patch("requests.Session.post", return_value=Resp(token_status, {"access_token": "jwt"})):
        return Airflow("http://airflow:8080/", "admin", "pw")


def test_negotiates_v2_with_jwt():
    af = client(200)
    assert af.version == "v2"
    assert af.session.headers["Authorization"] == "Bearer jwt"


def test_falls_back_to_v1_basic_auth():
    af = client(404)
    assert af.version == "v1"
    assert af.session.auth == ("admin", "pw")


def test_auth_failure_raises():
    with pytest.raises(CIError):
        client(401)


def test_negotiate_retries_connection_errors(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda *_: None)
    import requests

    calls = {"n": 0}

    def fake_post(*_a, **_k):
        calls["n"] += 1
        if calls["n"] < 3:
            raise requests.ConnectionError("no route")
        return Resp(200, {"access_token": "jwt"})

    with mock.patch("requests.Session.post", side_effect=fake_post):
        af = Airflow("http://airflow:8080/", "admin", "pw")
    assert af.version == "v2"
    assert calls["n"] == 3


def test_upsert_creates_on_404():
    af = client(200)
    calls = []

    def fake(method, url, **kw):
        calls.append((method, url))
        if method == "PATCH":
            return Resp(404)
        if method == "POST":
            return Resp(201)
        # read-after-write GET
        return Resp(200, {"key": "K_SECRET", "value": json.dumps({"a": 1})})

    with mock.patch.object(af.session, "request", side_effect=fake):
        af.upsert_variable("K_SECRET", {"a": 1})
    assert calls == [
        ("PATCH", "http://airflow:8080/api/v2/variables/K_SECRET"),
        ("POST", "http://airflow:8080/api/v2/variables"),
        ("GET", "http://airflow:8080/api/v2/variables/K_SECRET"),
    ]


def test_upsert_raises_when_get_after_save_misses():
    af = client(200)

    def fake(method, url, **kw):
        if method == "PATCH":
            return Resp(200, {"key": "K_SECRET", "value": "{}"})
        return Resp(404)

    with mock.patch.object(af.session, "request", side_effect=fake):
        with pytest.raises(CIError, match="GET returned 404"):
            af.upsert_variable("K_SECRET", {"a": 1})


def test_trigger_v2_sends_null_logical_date_and_tolerates_conflict():
    af = client(200)
    with mock.patch.object(af.session, "request", return_value=Resp(409)) as req:
        af.trigger("dag", "run-1")
    assert req.call_args.kwargs["json"] == {"dag_run_id": "run-1", "logical_date": None}


def test_trigger_retries_404_then_succeeds(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda *_: None)
    af = client(200)
    with mock.patch.object(af.session, "request", side_effect=[Resp(404), Resp(200, {})]) as req:
        af.trigger("dag", "run-1")
    assert req.call_count == 2


def test_retries_5xx_then_succeeds(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda *_: None)
    af = client(200)
    with mock.patch.object(af.session, "request", side_effect=[Resp(503), Resp(200, {"state": "success"})]):
        assert af.run_state("dag", "r") == "success"


def test_wait_for_run_returns_terminal_state(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda *_: None)
    af = client(200)
    states = [Resp(200, {"state": "running"}), Resp(200, {"state": "failed"})]
    with mock.patch.object(af.session, "request", side_effect=states):
        assert af.wait_for_run("dag", "r", timeout=60) == "failed"


def test_wait_for_run_survives_transient_api_errors(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda *_: None)
    af = client(200)
    af.run_state = mock.Mock(side_effect=[CIError("no route"), "running", "success"])
    assert af.wait_for_run("dag", "r", timeout=60, interval=1) == "success"


def test_wait_for_dag_uses_list_when_get_is_404(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda *_: None)
    af = client(200)
    listed = {"dags": [{"dag_id": "sale_DD", "has_import_errors": False}]}
    with mock.patch.object(af.session, "request", side_effect=[Resp(404), Resp(200, listed)]):
        af.wait_for_dag("sale_DD", timeout=30, interval=1)


def test_wait_for_dag_direct_get_without_import_errors(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda *_: None)
    af = client(200)
    with mock.patch.object(af.session, "request", return_value=Resp(200, {"dag_id": "sale_DD", "has_import_errors": False})):
        af.wait_for_dag("sale_DD", timeout=30, interval=1)


def test_get_variable_missing_returns_none():
    af = client(200)
    with mock.patch.object(af.session, "request", return_value=Resp(404)):
        assert af.get_variable("nope") is None


def test_pause_tolerates_missing_dag():
    af = client(200)
    with mock.patch.object(af.session, "request", return_value=Resp(404)) as req:
        af.pause("gone")
    assert req.call_args.kwargs["json"] == {"is_paused": True}


def test_wait_until_idle_waits_for_active_tis(monkeypatch):
    """Teardown must not delete BASH_SECRETS while a TI is still up_for_retry."""
    monkeypatch.setattr("time.sleep", lambda *_: None)
    af = client(200)
    runs_busy = Resp(200, {"dag_runs": [{"dag_run_id": "e2e_1", "state": "failed"}]})
    runs_idle = Resp(200, {"dag_runs": [{"dag_run_id": "e2e_1", "state": "failed"}]})
    tis_busy = Resp(200, {"task_instances": [{"task_id": "m.t", "state": "up_for_retry"}]})
    tis_idle = Resp(200, {"task_instances": [{"task_id": "m.t", "state": "failed"}]})
    # _dag_runs + active_task_instances each call dagRuns; then TIs.
    side = [
        runs_busy,  # active_runs
        runs_busy,  # _dag_runs inside active_task_instances
        tis_busy,  # TIs still busy
        runs_idle,  # active_runs (second loop)
        runs_idle,  # _dag_runs inside active_task_instances
        tis_idle,  # TIs done
    ]
    with mock.patch.object(af.session, "request", side_effect=side):
        af.wait_until_idle("sale_DD", timeout=60, interval=1)


def test_active_runs_filters_terminal():
    af = client(200)
    body = {
        "dag_runs": [
            {"dag_run_id": "a", "state": "running"},
            {"dag_run_id": "b", "state": "failed"},
            {"dag_run_id": "c", "state": "queued"},
        ]
    }
    with mock.patch.object(af.session, "request", return_value=Resp(200, body)):
        active = af.active_runs("sale_DD")
    assert {r["dag_run_id"] for r in active} == {"a", "c"}

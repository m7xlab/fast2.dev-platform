import asyncio

import httpx
import pytest
from pydantic import SecretStr

from app.config import settings
from app.services import airflow_api


def _pages(monkeypatch, items, *, total=None, mutate=None):
    calls = []

    async def fake_request(method, path, *, timeout=30.0, **kwargs):
        params = kwargs["params"]
        calls.append(params)
        page = items[params["offset"]:params["offset"] + params["limit"]]
        data = {"dags": page, "total_entries": len(items) if total is None else total}
        return mutate(params, data) if mutate else data

    monkeypatch.setattr(airflow_api, "request", fake_request)
    return calls


def test_list_all_reads_to_total_entries_without_a_cap(monkeypatch):
    items = [{"dag_id": f"d{i}"} for i in range(25_000)]
    calls = _pages(monkeypatch, items)
    out = asyncio.run(airflow_api.list_all("/dags", "dags", params={"order_by": "dag_id"}))
    assert out == items
    assert len(calls) == 250 and calls[-1] == {"order_by": "dag_id", "limit": 100, "offset": 24_900}


def test_list_all_raises_on_an_empty_page_before_the_total(monkeypatch):
    _pages(monkeypatch, [{"dag_id": f"d{i}"} for i in range(150)], total=400)
    with pytest.raises(RuntimeError, match="empty page"):
        asyncio.run(airflow_api.list_all("/dags", "dags"))


def test_list_all_raises_when_the_count_differs_from_the_total(monkeypatch):
    def shrink(params, data):
        if params["offset"]:
            data["total_entries"] = 140
        return data

    _pages(monkeypatch, [{"dag_id": f"d{i}"} for i in range(150)], mutate=shrink)
    with pytest.raises(RuntimeError, match="total_entries is 140"):
        asyncio.run(airflow_api.list_all("/dags", "dags"))


def test_cursor_page_sends_an_empty_cursor_first_and_returns_the_next(monkeypatch):
    seen = []

    async def fake_request(method, path, *, timeout=30.0, **kwargs):
        seen.append((path, kwargs["params"], timeout))
        return {"dag_runs": [{"dag_run_id": "r1"}], "next_cursor": "abc", "total_entries": 1}

    monkeypatch.setattr(airflow_api, "request", fake_request)
    items, cursor = asyncio.run(airflow_api.cursor_page("/dags/~/dagRuns", "dag_runs",
                                                        params={"order_by": "id"}, cursor=""))
    assert items == [{"dag_run_id": "r1"}] and cursor == "abc"
    assert seen == [("/dags/~/dagRuns", {"order_by": "id", "limit": 100, "cursor": ""}, 15.0)]


def test_cursor_page_returns_none_after_the_last_page_and_rejects_an_empty_page_with_a_cursor(monkeypatch):
    replies = [{"dag_runs": [], "total_entries": 0}, {"dag_runs": [], "next_cursor": "more"}]

    async def fake_request(method, path, *, timeout=30.0, **kwargs):
        return replies.pop(0)

    monkeypatch.setattr(airflow_api, "request", fake_request)
    assert asyncio.run(airflow_api.cursor_page("/p", "dag_runs", params={}, cursor="x")) == ([], None)
    with pytest.raises(RuntimeError, match="empty page"):
        asyncio.run(airflow_api.cursor_page("/p", "dag_runs", params={}, cursor="x"))


def test_total_returns_total_entries_and_sends_no_cursor(monkeypatch):
    seen = []

    async def fake_request(method, path, *, timeout=30.0, **kwargs):
        seen.append(kwargs["params"])
        return {"dag_runs": [{}], "total_entries": 12_695}

    monkeypatch.setattr(airflow_api, "request", fake_request)
    assert asyncio.run(airflow_api.total("/dags/~/dagRuns", params={"start_date_gte": "x"})) == 12_695
    assert seen == [{"start_date_gte": "x", "limit": 1}]


def test_api_base_reads_only_the_api_url(monkeypatch):
    monkeypatch.setattr(settings, "data_orchestrator_base_url", "https://airflow.example.test/auth/login")
    monkeypatch.setattr(settings, "data_orchestrator_api_url", " http://api-server.svc:8080/ ")
    assert airflow_api.api_base() == "http://api-server.svc:8080"
    monkeypatch.setattr(settings, "data_orchestrator_api_url", "")
    assert airflow_api.api_base() == ""
    with pytest.raises(airflow_api.AirflowNotConfigured, match="DATA_ORCHESTRATOR_API_URL is not set"):
        asyncio.run(airflow_api.request("GET", "/dags"))


def test_dbt_init_triggers_a_dag_run_through_the_api_url(monkeypatch):
    from app.services.dbt_init import airflow_client

    monkeypatch.setattr(settings, "data_orchestrator_base_url", "")
    monkeypatch.setattr(settings, "data_orchestrator_api_url", "http://api-server.svc:8080")
    monkeypatch.setattr(settings, "data_orchestrator_base_user", "svc")
    monkeypatch.setattr(settings, "data_orchestrator_base_user_password", SecretStr("pw"))
    monkeypatch.setattr(airflow_api, "_TOKEN", {"value": None, "expires": 0.0})
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url)))
        if request.url.path == "/auth/token":
            return httpx.Response(200, json={"access_token": "t"})
        return httpx.Response(200, json={"dag_run_id": "manual__1"})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler)))
    out = asyncio.run(airflow_client.trigger_dag_run("dbt_build", {"a": 1}))
    assert out == {"dag_run_id": "manual__1"}
    assert seen == [("POST", "http://api-server.svc:8080/auth/token"),
                    ("POST", "http://api-server.svc:8080/api/v2/dags/dbt_build/dagRuns")]

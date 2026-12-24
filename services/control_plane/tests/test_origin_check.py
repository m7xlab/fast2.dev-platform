import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.middleware.origin_check import OriginCheckMiddleware


@pytest.fixture
def client():
    app = FastAPI()
    app.add_middleware(OriginCheckMiddleware)

    @app.post("/w")
    def write():
        return {"ok": True}

    @app.get("/r")
    def read():
        return {"ok": True}

    return TestClient(app, base_url="https://console.example.com")


COOKIE = {"Cookie": "f2d_access_token=t"}


def test_same_origin_write_with_cookie_passes(client):
    assert client.post("/w", headers={**COOKIE, "Origin": "https://console.example.com"}).status_code == 200


@pytest.mark.parametrize("origin", ["https://airflow.example.com", "https://evil.example", "null"])
def test_cross_site_write_with_cookie_is_refused(client, origin):
    assert client.post("/w", headers={**COOKIE, "Origin": origin}).status_code == 403


def test_referer_is_used_when_origin_is_missing(client):
    assert client.post("/w", headers={**COOKIE, "Referer": "https://evil.example/x"}).status_code == 403
    assert client.post("/w", headers={**COOKIE, "Referer": "https://console.example.com/admin"}).status_code == 200


def test_bearer_token_and_reads_are_not_checked(client):
    assert client.post("/w", headers={**COOKIE, "Origin": "https://evil.example", "Authorization": "Bearer x"}).status_code == 200
    assert client.get("/r", headers={**COOKIE, "Origin": "https://evil.example"}).status_code == 200


def test_forwarded_host_is_the_console_host(client):
    headers = {**COOKIE, "Origin": "https://data.example.com", "X-Forwarded-Host": "data.example.com"}
    assert client.post("/w", headers=headers).status_code == 200


def test_session_cookie_in_a_second_cookie_header_is_seen(client):
    headers = [("cookie", "theme=dark"), ("cookie", "f2d_access_token=t"), ("origin", "https://evil.example")]
    assert client.post("/w", headers=headers).status_code == 403


def test_plain_http_origin_is_refused(client):
    assert client.post("/w", headers={**COOKIE, "Origin": "http://console.example.com"}).status_code == 403


def test_empty_host_is_refused(client):
    headers = {**COOKIE, "Origin": "null", "X-Forwarded-Host": ",console.example.com"}
    assert client.post("/w", headers=headers).status_code == 403


def test_empty_forwarded_proto_is_refused(client):
    headers = {**COOKIE, "Origin": "https://console.example.com", "X-Forwarded-Proto": ",https"}
    assert client.post("/w", headers=headers).status_code == 403

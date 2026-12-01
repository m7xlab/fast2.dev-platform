from urllib.parse import parse_qs, urlparse

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.routers import auth


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(auth.router)
    return TestClient(app, base_url="https://testserver")


def test_logout_returns_keycloak_end_session_url_with_id_token_hint():
    c = _client()
    c.cookies.set("f2d_id_token", "idtok", path="/api/auth/logout")
    c.cookies.set("refresh_token", "rt")
    r = c.post("/api/auth/logout")
    assert r.status_code == 200
    url = urlparse(r.json()["logout_url"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == f"{settings.keycloak_issuer}/protocol/openid-connect/logout"
    q = parse_qs(url.query)
    assert q["id_token_hint"] == ["idtok"]
    assert q["post_logout_redirect_uri"] == [f"{settings.public_base_url}/login"]
    cleared = " ".join(r.headers.get_list("set-cookie"))
    assert "refresh_token=" in cleared and "f2d_access_token=" in cleared


def test_logout_without_id_token_still_returns_url():
    r = _client().post("/api/auth/logout")
    q = parse_qs(urlparse(r.json()["logout_url"]).query)
    assert "id_token_hint" not in q and q["client_id"] == [settings.keycloak_client_id]

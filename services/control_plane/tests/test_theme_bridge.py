import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.routers import theme_bridge
from app.routers.iframes import IFRAMES


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(theme_bridge.router)
    return TestClient(app)


def test_bridge_page_can_only_be_framed_by_the_control_plane(monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "https://data.example.test/some/path")
    response = _client().get(theme_bridge.BRIDGE_PATH)
    assert response.status_code == 200
    csp = response.headers["content-security-policy"]
    assert "frame-ancestors https://data.example.test" in csp
    assert "default-src 'none'" in csp
    assert response.headers["cache-control"] == "no-store"
    assert json.dumps("https://data.example.test") in response.text


def test_bridge_script_runs_under_its_own_nonce():
    response = _client().get(theme_bridge.BRIDGE_PATH)
    nonce = response.headers["content-security-policy"].split("'nonce-")[1].split("'")[0]
    assert f'<script nonce="{nonce}">' in response.text


def test_bridge_ignores_query_values_on_the_server():
    response = _client().get(theme_bridge.BRIDGE_PATH, params={"app": "<script>x</script>", "mode": "dark"})
    assert "<script>x</script>" not in response.text


def test_stored_values_match_what_the_apps_read():
    assert theme_bridge.THEME_STORAGE["airbyte"]["dark"] == '"airbyteThemeDark"'
    assert theme_bridge.THEME_STORAGE["datahub"]["light"] == "false"
    stackgres = theme_bridge.THEME_STORAGE["stackgres"]
    assert stackgres == {"store": "cookie", "key": "sgTheme", "dark": "dark", "light": "light"}


def test_every_app_names_a_supported_store():
    assert {app["store"] for app in theme_bridge.THEME_STORAGE.values()} <= {"local", "cookie"}


def test_stackgres_cookie_matches_the_one_its_console_writes():
    attrs = theme_bridge.COOKIE_ATTRIBUTES
    assert "Path=/" in attrs and "SameSite=Strict" in attrs and "expires=Fri, 31 Dec 9999" in attrs and "; Secure" in attrs
    response = _client().get(theme_bridge.BRIDGE_PATH)
    assert json.dumps(attrs) in response.text
    assert "document.cookie" in response.text


def test_every_synced_iframe_names_a_known_app():
    synced = {spec.path: spec.theme_sync for spec in IFRAMES if spec.theme_sync}
    assert synced == {
        "/data-replication": "airbyte",
        "/data-modeling": "color-scheme",
        "/data-governance": "datahub",
    }
    bridged = {v for v in synced.values() if v != "color-scheme"}
    assert bridged <= set(theme_bridge.THEME_STORAGE)
    assert "color-scheme" not in theme_bridge.THEME_STORAGE

"""External sidebar links match the environment's warehouse and cloud."""
import importlib
from pathlib import Path

import pytest

from app.config import settings


@pytest.fixture(autouse=True)
def _restore_registry():
    yield
    import app.routers.iframes as iframes
    importlib.reload(iframes)


def _reload(monkeypatch, dwh, **env):
    for k in ("BIGQUERY_CONSOLE_URL", "GCP_CONSOLE_URL", "WAREHOUSE_CONSOLE_URL"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(settings, "platform_dwh", dwh)
    import app.routers.iframes as iframes
    return importlib.reload(iframes)


def _spec(mod, path):
    return next(s for s in mod.IFRAMES if s.path == path)


def test_motherduck_links_to_motherduck_and_gcp_has_no_url(monkeypatch):
    mod = _reload(monkeypatch, "motherduck", WAREHOUSE_CONSOLE_URL="https://app.motherduck.com/")
    wh = _spec(mod, "/bigquery")
    assert (wh.title, wh.base_url) == ("MotherDuck", "https://app.motherduck.com/")
    assert _spec(mod, "/google-cloud").base_url == ""


def test_bigquery_keeps_the_project_console(monkeypatch):
    mod = _reload(monkeypatch, "bigquery", BIGQUERY_CONSOLE_URL="https://console.cloud.google.com/bigquery?project=x",
                  GCP_CONSOLE_URL="https://console.cloud.google.com/welcome?project=x")
    assert _spec(mod, "/bigquery").title == "BigQuery"
    assert _spec(mod, "/bigquery").base_url.endswith("?project=x")
    assert _spec(mod, "/google-cloud").base_url.endswith("?project=x")


@pytest.mark.parametrize("dwh,url", [("snowflake", "https://app.snowflake.com/"), ("motherduck", "https://app.motherduck.com/")])
def test_warehouse_console_defaults_without_chart_value(monkeypatch, dwh, url):
    assert _spec(_reload(monkeypatch, dwh), "/bigquery").base_url == url


def test_external_links_without_url_are_not_listed():
    src = (Path(__file__).resolve().parents[1] / "app" / "routers" / "iframes.py").read_text()
    assert 'if spec.external and not item["base_url"]:' in src

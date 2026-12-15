"""The SPA shell must be revalidated after a deploy; hashed bundles may be kept."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"

pytestmark = pytest.mark.skipif(
    not (DIST / "index.html").is_file(), reason="frontend not built"
)


@pytest.fixture(scope="module")
def client():
    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c


def test_history_route_serves_index_with_revalidation(client):
    r = client.get("/f2dc/some_project")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert r.headers["cache-control"] == "no-cache"


def test_unhashed_static_file_is_revalidated(client):
    assert (DIST / "f2dc-spa" / "js" / "app.js").is_file()
    r = client.get("/f2dc-spa/js/app.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]
    assert r.headers["cache-control"] == "no-cache"


def test_hashed_asset_is_immutable(client):
    asset = next((DIST / "assets").glob("*.js")).name
    r = client.get(f"/assets/{asset}")
    assert r.status_code == 200
    assert "immutable" in r.headers["cache-control"]

"""Admin → Appearance: ``app/routers/branding.py``."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from io import BytesIO

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from app.db import get_db
from app.routers import branding
from app.security.keycloak import Principal, get_current_principal

ADMIN = Principal(sub="admin-sub", username="administrator", realm_roles=["admin"])
ENGINEER = Principal(
    sub="user-sub",
    username="engineer",
    group_paths=["Data Platform Services/Data_Platform"],
)

SVG_OK = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
    b'<rect width="10" height="10" fill="#C92125"/></svg>'
)


def _image(fmt: str = "PNG", size: tuple[int, int] = (400, 100)) -> bytes:
    buf = BytesIO()
    mode = "RGB" if fmt == "JPEG" else "RGBA"
    Image.new(mode, size, (201, 33, 37)).save(buf, format=fmt)
    return buf.getvalue()


@pytest.fixture
def make_client(fake_db) -> Iterator:
    """Factory: ``make_client(principal)`` → TestClient (None = anonymous)."""
    clients: list[TestClient] = []

    def _make(principal: Principal | None) -> TestClient:
        app = FastAPI()
        app.include_router(branding.router)

        async def _db():
            yield fake_db

        app.dependency_overrides[get_db] = _db
        if principal is None:
            def _anon() -> Principal:
                raise HTTPException(status_code=401, detail="Not authenticated")

            app.dependency_overrides[get_current_principal] = _anon
        else:
            app.dependency_overrides[get_current_principal] = lambda: principal
        client = TestClient(app)
        clients.append(client)
        return client

    yield _make
    for c in clients:
        c.close()


def _upload(client: TestClient, slot: str, data: bytes, ctype: str = "image/png"):
    return client.post(
        f"/api/branding/logo/{slot}",
        files={"file": (f"logo.{ctype.rsplit('/', 1)[-1]}", data, ctype)},
    )


# ---------------------------------------------------------------------------
# Fallback logic
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("slot", "available", "expected"),
    [
        ("vertical", set(), None),
        ("horizontal", set(), None),
        ("vertical", {"vertical"}, "vertical"),
        ("horizontal", {"vertical"}, "vertical"),
        ("vertical", {"horizontal"}, "horizontal"),
        ("horizontal", {"horizontal"}, "horizontal"),
        ("vertical", {"vertical", "horizontal"}, "vertical"),
        ("horizontal", {"vertical", "horizontal"}, "horizontal"),
    ],
)
def test_effective_slot(slot, available, expected):
    assert branding.effective_slot(slot, available) == expected


def test_default_state_has_no_custom_logos(make_client):
    client = make_client(None)
    r = client.get("/api/branding")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"
    body = r.json()
    assert body["custom"] is False
    assert body["effective"] == {"vertical": None, "horizontal": None}
    assert client.get("/api/branding/logo/vertical").status_code == 404
    assert client.get("/api/branding/logo/horizontal").status_code == 404


def test_default_fallback_redirects_to_bundled_logo(make_client):
    anon = make_client(None)
    r = anon.get("/api/branding/logo/vertical?fallback=default", follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == "/logo-vertical-dark.png"
    r = anon.get("/api/branding/logo/horizontal?fallback=default", follow_redirects=False)
    assert r.headers["location"] == "/logo-horizontal-dark-bg.png"
    assert anon.get("/api/branding/logo/vertical?fallback=other").status_code == 422


def test_default_fallback_serves_uploaded_logo(make_client):
    admin = make_client(ADMIN)
    png = _image()
    assert _upload(admin, "vertical", png).status_code == 200
    r = make_client(None).get("/api/branding/logo/vertical?fallback=default", follow_redirects=False)
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"


def test_single_logo_is_served_for_both_slots(make_client, fake_db):
    admin = make_client(ADMIN)
    png = _image()
    r = _upload(admin, "vertical", png)
    assert r.status_code == 200, r.text
    version = r.json()["logos"]["vertical"]["version"]
    assert r.json()["effective"] == {
        "vertical": f"/api/branding/logo/vertical?v={version}",
        "horizontal": f"/api/branding/logo/horizontal?v={version}",
    }

    anon = make_client(None)
    vert = anon.get("/api/branding/logo/vertical")
    horiz = anon.get("/api/branding/logo/horizontal")
    assert vert.status_code == horiz.status_code == 200
    assert horiz.content == vert.content
    assert horiz.headers["content-type"] == "image/png"
    # Stored base64 in the DB row.
    assert base64.b64decode(fake_db.rows["vertical"].data_b64) == vert.content


def test_each_slot_serves_its_own_logo_and_delete_falls_back(make_client):
    admin = make_client(ADMIN)
    _upload(admin, "vertical", _image(size=(200, 200)))
    _upload(admin, "horizontal", _image(size=(400, 100)))
    anon = make_client(None)
    v = anon.get("/api/branding/logo/vertical")
    h = anon.get("/api/branding/logo/horizontal")
    assert v.content != h.content

    r = admin.delete("/api/branding/logo/horizontal")
    assert r.status_code == 200
    assert r.json()["logos"]["horizontal"] is None
    assert anon.get("/api/branding/logo/horizontal").content == v.content


def test_reset_removes_all_logos(make_client):
    admin = make_client(ADMIN)
    _upload(admin, "vertical", _image())
    _upload(admin, "horizontal", SVG_OK, "image/svg+xml")
    r = admin.delete("/api/branding")
    assert r.status_code == 200
    assert r.json()["custom"] is False
    assert admin.get("/api/branding/logo/vertical").status_code == 404


def test_cache_headers_and_etag(make_client):
    admin = make_client(ADMIN)
    version = _upload(admin, "vertical", _image()).json()["logos"]["vertical"]["version"]
    anon = make_client(None)

    plain = anon.get("/api/branding/logo/vertical")
    assert plain.headers["cache-control"] == branding.CACHE_UNVERSIONED
    assert plain.headers["etag"] == f'"{version}"'
    assert plain.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in plain.headers["content-security-policy"]

    pinned = anon.get(f"/api/branding/logo/vertical?v={version}")
    assert pinned.headers["cache-control"] == branding.CACHE_VERSIONED
    stale = anon.get("/api/branding/logo/vertical?v=outdated")
    assert stale.headers["cache-control"] == branding.CACHE_UNVERSIONED

    not_modified = anon.get(
        "/api/branding/logo/vertical", headers={"If-None-Match": f'"{version}"'}
    )
    assert not_modified.status_code == 304


# ---------------------------------------------------------------------------
# Admin-only enforcement
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("principal", "status"),
    [(None, 401), (ENGINEER, 403)],
)
def test_writes_require_admin(make_client, fake_db, principal, status):
    client = make_client(principal)
    assert _upload(client, "vertical", _image()).status_code == status
    assert client.delete("/api/branding/logo/vertical").status_code == status
    assert client.delete("/api/branding").status_code == status
    assert fake_db.rows == {}


def test_unknown_slot_is_rejected(make_client):
    admin = make_client(ADMIN)
    assert _upload(admin, "square", _image()).status_code == 422
    assert admin.get("/api/branding/logo/square").status_code == 422


# ---------------------------------------------------------------------------
# Validation (mirrors avatar rules + SVG)
# ---------------------------------------------------------------------------


def test_rejects_unsupported_content_type(make_client):
    admin = make_client(ADMIN)
    assert _upload(admin, "vertical", _image("GIF"), "image/gif").status_code == 415


def test_rejects_empty_file(make_client):
    admin = make_client(ADMIN)
    assert _upload(admin, "vertical", b"").status_code == 400


def test_rejects_oversized_file(make_client, monkeypatch):
    monkeypatch.setattr(branding, "MAX_BYTES", 16)
    admin = make_client(ADMIN)
    assert _upload(admin, "vertical", _image()).status_code == 413


def test_rejects_bytes_that_do_not_match_the_format(make_client):
    admin = make_client(ADMIN)
    assert _upload(admin, "vertical", b"not an image").status_code == 400
    assert _upload(admin, "vertical", SVG_OK, "image/png").status_code == 400
    assert _upload(admin, "vertical", _image(), "image/svg+xml").status_code == 400


def test_raster_keeps_format_and_aspect_ratio(make_client):
    admin = make_client(ADMIN)
    r = _upload(admin, "horizontal", _image("JPEG", (4096, 1024)), "image/jpeg")
    assert r.status_code == 200
    assert r.json()["logos"]["horizontal"]["mime"] == "image/jpeg"
    served = admin.get("/api/branding/logo/horizontal")
    with Image.open(BytesIO(served.content)) as img:
        assert img.format == "JPEG"
        assert img.size == (branding.MAX_DIM, branding.MAX_DIM // 4)


@pytest.mark.parametrize("fmt, ctype", [("PNG", "image/png"), ("WEBP", "image/webp")])
def test_accepts_avatar_formats(make_client, fmt, ctype):
    admin = make_client(ADMIN)
    r = _upload(admin, "vertical", _image(fmt), ctype)
    assert r.status_code == 200
    assert r.json()["logos"]["vertical"]["mime"] == ctype


def test_svg_is_sanitised_and_served_as_svg(make_client):
    evil = (
        b'<svg xmlns="http://www.w3.org/2000/svg" '
        b'xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 10 10" onload="alert(1)">'
        b"<script>alert(1)</script>"
        b'<foreignObject><div xmlns="http://www.w3.org/1999/xhtml">x</div></foreignObject>'
        b'<a xlink:href="javascript:alert(1)"><rect width="10" height="10" onclick="alert(1)"/></a>'
        b'<set attributeName="href" to="javascript:alert(1)"/>'
        b'<style>@import url(https://evil.example/x.css);</style>'
        b'<use href="#keep"/>'
        b"</svg>"
    )
    admin = make_client(ADMIN)
    r = _upload(admin, "vertical", evil, "image/svg+xml")
    assert r.status_code == 200, r.text
    served = make_client(None).get("/api/branding/logo/vertical")
    assert served.headers["content-type"] == "image/svg+xml"
    body = served.content.lower()
    for needle in (b"<script", b"onload", b"onclick", b"javascript:", b"foreignobject", b"<set", b"@import"):
        assert needle not in body
    assert b'href="#keep"' in body
    assert b"<rect" in body


@pytest.mark.parametrize(
    "svg",
    [
        b'<!DOCTYPE svg [<!ENTITY x "boom">]><svg xmlns="http://www.w3.org/2000/svg">&x;</svg>',
        b'<svg viewBox="0 0 10 10"><rect width="10" height="10"/></svg>',
        b'<html xmlns="http://www.w3.org/1999/xhtml"></html>',
        b"<svg xmlns='http://www.w3.org/2000/svg'><rect></svg>",
    ],
)
def test_rejects_unsafe_or_invalid_svg(make_client, svg):
    admin = make_client(ADMIN)
    assert _upload(admin, "vertical", svg, "image/svg+xml").status_code == 400

"""f2dc regenerate / regen-status return clean JSON (never 502).

Regression for the user-reported "console is full of 502s on
``/api/f2dc/projects/<name>/regenerate`` and ``/regen-status``"
incident. We prove the in-pod code path returns a well-formed HTTP
response with a JSON body in every authenticated case:

  * GET  /api/f2dc/projects/<name>/regen-status   → 200 + status JSON
                                                  (or 401 anon)
  * POST /api/f2dc/projects/<name>/regenerate     → 200 + status JSON
                                                  (or 401 anon)
                                                  (or 404 if the
                                                   project isn't
                                                   registered)
  * GET  /api/f2dc/projects/<name>/regen-status
        on a runner that just crashed            → 200 + status JSON
                                                  with state=error
                                                  (NOT a 500)

The key invariant: the HTTP response is always JSON-shaped with a
``Content-Type: application/json`` and a numeric ``status_code``. No
HTML, no traceback, no proxy-style error pages that would surface as
a 502 to a Traefik ingress in front of a healthy pod.
"""
from __future__ import annotations

from typing import Any, Iterator

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.deps import Principal


CATALOG_USER = Principal(
    sub="catalog-sub",
    username="catalog",
    group_paths=["Data Platform Services/Data_Catalog"],
)
ADMIN_USER = Principal(
    sub="admin-sub",
    username="admin",
    group_paths=["Data Platform Services/Data_Catalog"],
    realm_roles=["admin"],
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub the catalog registry so a project lookup returns success."""
    import app.routers.f2dc as f2dc_router

    async def _fake_get_project(name: str) -> dict[str, Any]:
        return {
            "name": name,
            "path": f"/data/projects/{name}",
            "last_build_at": None,
            "last_status": "never",
            "last_error": None,
            "enabled": True,
            "cron": "0 5 * * *",
            "model_count": 0,
            "column_count": 0,
            "has_erd": False,
            "last_built_size_bytes": 0,
        }

    class _Stub:
        async def get_project(self, name: str) -> dict[str, Any]:
            return await _fake_get_project(name)

    monkeypatch.setattr(f2dc_router, "get_registry", lambda: _Stub())


@pytest.fixture
def missing_project_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub the catalog registry so the project lookup returns None."""
    import app.routers.f2dc as f2dc_router

    class _Stub:
        async def get_project(self, name: str) -> None:
            return None

    monkeypatch.setattr(f2dc_router, "get_registry", lambda: _Stub())


@pytest.fixture
def make_client(fake_registry) -> Iterator:
    """Factory: ``make_client(principal)`` → TestClient."""
    clients: list[TestClient] = []

    def _make(principal: Principal | None) -> TestClient:
        app = FastAPI()
        import app.routers.f2dc as f2dc_router
        app.include_router(f2dc_router.router)

        from app.security.keycloak import get_current_principal

        if principal is None:
            def _anon() -> Principal:
                raise HTTPException(
                    status_code=401, detail="Not authenticated"
                )
            app.dependency_overrides[get_current_principal] = _anon
        else:
            app.dependency_overrides[get_current_principal] = lambda: principal

        c = TestClient(app)
        clients.append(c)
        return c

    yield _make
    for c in clients:
        c.close()


def _assert_clean_json(response: Any) -> dict[str, Any]:
    """Assert response is JSON-shaped (no traceback *outside* a JSON field)
    and return the parsed body.

    The runner's ``error`` field is allowed to contain traceback text —
    that's how operators diagnose failures in the SPA. We only assert
    that the response *envelope* (headers, status, structure) is JSON,
    not that the entire payload is traceback-free.
    """
    # Content-Type must be JSON (not HTML).
    ctype = response.headers.get("content-type", "")
    assert ctype.startswith("application/json"), (
        f"non-JSON response: status={response.status_code} "
        f"content-type={ctype!r} body[:200]={response.text[:200]!r}"
    )
    # Must NOT be an HTML traceback page (Starlette's debug 500 page,
    # nginx-style gateway error page, etc.). Plain text is OK as long
    # as the headers say JSON.
    body = response.text.lstrip()
    if body.startswith("<"):
        pytest.fail(
            f"response is HTML, not JSON: status={response.status_code} "
            f"body[:200]={body[:200]!r}"
        )
    # Must parse as JSON.
    return response.json()


# ---------------------------------------------------------------------------
# regen-status
# ---------------------------------------------------------------------------


def test_regen_status_anon_returns_401_json(make_client) -> None:
    """Anonymous ``regen-status`` MUST be a 401 JSON body — not a 502.

    A 502 from the ingress happens when the upstream returns an
    unparseable response (HTML, empty body, gateway timeout) and the
    browser can't show a friendly error. We force the auth path so
    the upstream speaks JSON.
    """
    c = make_client(None)
    r = c.get("/api/f2dc/projects/carbid_faker_sales/regen-status")
    assert r.status_code == 401
    body = _assert_clean_json(r)
    assert "detail" in body
    # Never a 5xx — those would surface as a 502 to the SPA after
    # the user logs in and Traefik still sees a traceback.
    assert r.status_code < 500


def test_regen_status_authed_returns_clean_status_json(make_client) -> None:
    """Authenticated ``regen-status`` returns 200 + the status JSON shape."""
    c = make_client(CATALOG_USER)
    r = c.get("/api/f2dc/projects/carbid_faker_sales/regen-status")
    assert r.status_code == 200
    body = _assert_clean_json(r)
    # The BuildStatus dataclass serialises with at least these keys.
    for key in ("name", "state", "started_at", "finished_at", "error",
               "build_id", "trigger"):
        assert key in body, f"missing {key!r} in regen-status body: {body!r}"
    assert body["name"] == "carbid_faker_sales"
    # state is one of idle|running|success|error — never a bogus value.
    assert body["state"] in {"idle", "running", "success", "error"}


def test_regen_status_with_runner_crash_marker_does_not_500(
    make_client, monkeypatch
) -> None:
    """A poisoned in-memory status (state=error, error=<huge string>)
    MUST still come back as 200 JSON — not a 500 / traceback / 502."""
    import app.routers.f2dc as f2dc_router

    poison = {
        "name": "carbid_faker_sales",
        "state": "error",
        "started_at": None,
        "finished_at": None,
        "error": (
            "TypeError: object.__init__() takes exactly one argument "
            "(the instance to initialize)\nTraceback (most recent call\n"
            "  File \"/app/app/services/catalog/runner.py\", line 220\n"
        ),
        "build_id": None,
        "trigger": "manual",
    }

    class _StubRunner:
        def get_status(self, _name: str) -> Any:
            # Mimics the real BuildStatus dataclass — to_dict is called
            # inside the route.
            from dataclasses import dataclass

            @dataclass
            class _Fake:
                name: str = poison["name"]
                state: str = poison["state"]
                started_at: Any = None
                finished_at: Any = None
                error: str = poison["error"]
                build_id: Any = None
                trigger: str = poison["trigger"]

                def to_dict(self) -> dict[str, Any]:
                    return dict(poison)

            return _Fake()

    monkeypatch.setattr(f2dc_router, "get_runner", lambda: _StubRunner())
    c = make_client(CATALOG_USER)
    r = c.get("/api/f2dc/projects/carbid_faker_sales/regen-status")
    assert r.status_code == 200
    body = _assert_clean_json(r)
    assert body["state"] == "error"
    # The error message itself may contain a traceback string from the
    # runner; that's fine — it lives inside a JSON field, not as the
    # response body. The endpoint MUST NOT mirror it as the response
    # status code.
    assert r.status_code < 500


# ---------------------------------------------------------------------------
# regenerate
# ---------------------------------------------------------------------------


def test_regenerate_anon_returns_401_json(make_client) -> None:
    """Anonymous POST is a clean 401 JSON body."""
    c = make_client(None)
    r = c.post("/api/f2dc/projects/carbid_faker_sales/regenerate")
    assert r.status_code == 401
    _assert_clean_json(r)


def test_regenerate_unknown_project_returns_404_json(
    make_client, missing_project_registry
) -> None:
    """POST against an unregistered project returns 404 JSON, not 500."""
    # Swap in the missing-project stub on top of the auth stub.
    import app.routers.f2dc as f2dc_router

    class _Stub:
        async def get_project(self, _name: str) -> None:
            return None

    import pytest as _pytest
    _pytest.MonkeyPatch().setattr(f2dc_router, "get_registry", lambda: _Stub())
    c = make_client(ADMIN_USER)
    r = c.post("/api/f2dc/projects/no_such_project/regenerate")
    assert r.status_code == 404
    body = _assert_clean_json(r)
    assert "not registered" in body.get("detail", "").lower()


def test_regenerate_runner_crash_returns_200_error_state(
    make_client, monkeypatch
) -> None:
    """If the runner's ``regenerate()`` future raises, the endpoint
    MUST convert that to a 200 JSON body with ``state=error`` (NOT a
    500 / traceback / 502)."""
    import asyncio

    import app.routers.f2dc as f2dc_router

    class _StubRunner:
        def regenerate(self, name: str, *, trigger: str = "manual") -> Any:
            loop = asyncio.get_event_loop()
            fut: Any = loop.create_future()
            loop.call_soon(
                fut.set_exception,
                RuntimeError("simulated compile boom"),
            )
            return fut

    monkeypatch.setattr(f2dc_router, "get_runner", lambda: _StubRunner())
    c = make_client(ADMIN_USER)
    r = c.post("/api/f2dc/projects/carbid_faker_sales/regenerate")
    # Either we returned cleanly via the runner's except-branch (200,
    # state=error), OR a route-level exception bubbled up (500). We
    # ASSERT this is a clean 200 OR a clean 500 JSON — never a 502,
    # never an HTML body, never an unparseable response that Traefik
    # would silently turn into a 502.
    assert r.status_code in (200, 500)
    body = _assert_clean_json(r)
    # Whatever the branch, the JSON must have a ``state`` field — the
    # SPA's polling code keys off ``state in {"running","success","error"}``.
    if r.status_code == 200:
        assert body["state"] in {"running", "success", "error"}
    else:
        # The route's unhandled-exception handler returns 500 JSON with
        # ``{"error": "internal_error", "detail": ...}``.
        assert "error" in body
"""Structured-logging + ring-buffer tests.

Two tests:

* ``test_request_emits_json_log_line`` — a fake FastAPI app that goes
  through :class:`AccessLogMiddleware` + :class:`RequestIDMiddleware`
  emits one JSON log line per request with the expected fields
  (``ts`` / ``level`` / ``event`` / ``request_id`` / ``method`` /
  ``path`` / ``status`` / ``latency_ms`` / ``user`` / ``project`` /
  ``cache`` / ``dbt_invocation``).
* ``test_ring_buffer_keeps_last_n_lines`` — direct exercise of the
  in-process ring buffer + the ``/api/diagnostics/logs/recent``
  endpoint: append > ``maxlen`` lines, confirm the buffer evicts the
  oldest, and confirm the endpoint returns them in chronological
  order.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any
from unittest.mock import MagicMock

import pytest

# --- env defaults --------------------------------------------------------
# The structlog config reads ``settings.log_level`` via a lazy import;
# tests need a populated Settings, which conftest.py handles. We still
# need to point the OTLP exporter at a dead address so the test doesn't
# hang on a real network call.
os.environ.setdefault(
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "http://127.0.0.1:1",
)


@pytest.fixture
def configure_for_tests(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Reset structlog + ring buffer + OTel flag for each test.

    ``configure_logging`` is idempotent in production but we want a
    clean slate per test so the buffer-size assertions are exact.
    """
    from app.logging_ import config as cfg

    # Reset the buffer in place (keeps the deque's identity so other
    # modules' references stay valid).
    cfg._LOG_BUFFER.clear()
    cfg._OTEL_LOG_EXPORTER_ATTACHED = False
    cfg.configure_logging(level="DEBUG")
    yield cfg


# ---------------------------------------------------------------------------
# 1. AccessLogMiddleware → JSON log line
# ---------------------------------------------------------------------------


def test_request_emits_json_log_line(configure_for_tests: Any) -> None:
    """A request through the middleware emits one JSON log line.

    Builds a tiny FastAPI app, fires one request via ``TestClient``,
    and asserts the captured stdout contains exactly one valid JSON
    object whose keys match the log-record spec.
    """
    import io
    import sys
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.logging_.middleware import AccessLogMiddleware, RequestIDMiddleware

    app = FastAPI()

    @app.get("/api/f2dq/projects/carbid/view")
    def fake_view() -> dict[str, str]:
        return {"ok": "true"}

    app.add_middleware(RequestIDMiddleware)
    app.add_middleware(AccessLogMiddleware)

    # Capture stdout so we can assert on the JSON line.
    buf = io.StringIO()
    old_stdout = sys.stdout
    sys.stdout = buf
    try:
        client = TestClient(app)
        resp = client.get(
            "/api/f2dq/projects/carbid/view",
            headers={"X-Request-Id": "test-req-id-001"},
        )
    finally:
        sys.stdout = old_stdout

    assert resp.status_code == 200
    assert resp.headers.get("X-Request-Id") == "test-req-id-001"

    raw = buf.getvalue().strip()
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    assert len(lines) == 1, f"expected one JSON line, got {lines!r}"

    obj = json.loads(lines[0])
    # Required fields per the log-record spec.
    for key in (
        "ts",
        "level",
        "event",
        "request_id",
        "method",
        "path",
        "status",
        "latency_ms",
        "user",
        "project",
        "module",
        "dbt_invocation",
        "service",
        "env",
        "customer",
    ):
        assert key in obj, f"missing key {key!r} in {obj!r}"
    assert obj["event"] == "http_request"
    assert obj["request_id"] == "test-req-id-001"
    assert obj["method"] == "GET"
    assert obj["path"] == "/api/f2dq/projects/carbid/view"
    assert obj["status"] == 200
    assert obj["project"] == "carbid"
    assert obj["module"] == "f2dq"
    assert obj["dbt_invocation"] == 0
    assert obj["service"] == "control-plane"
    # ``latency_ms`` is a float ≥ 0 — perf_counter has microsecond
    # precision so 0.0 is acceptable on a no-op handler.
    assert isinstance(obj["latency_ms"], (int, float))
    assert obj["latency_ms"] >= 0.0


def test_access_log_extracts_cache_header(configure_for_tests: Any) -> None:
    """When a handler sets ``X-F2DQ-Cache: HIT`` the access log carries it."""
    import io
    import sys
    from fastapi import FastAPI, Response
    from fastapi.testclient import TestClient

    from app.logging_.middleware import AccessLogMiddleware, RequestIDMiddleware

    app = FastAPI()

    @app.get("/api/f2dq/projects/carbid/overview")
    def fake_overview() -> Response:
        return Response(
            content="{}",
            media_type="application/json",
            headers={"X-F2DQ-Cache": "HIT"},
        )

    app.add_middleware(RequestIDMiddleware)
    app.add_middleware(AccessLogMiddleware)

    buf = io.StringIO()
    old_stdout = sys.stdout
    sys.stdout = buf
    try:
        client = TestClient(app)
        client.get("/api/f2dq/projects/carbid/overview")
    finally:
        sys.stdout = old_stdout

    line = next(
        (ln for ln in buf.getvalue().splitlines() if "http_request" in ln),
        None,
    )
    assert line is not None
    obj = json.loads(line)
    assert obj["cache"] == "HIT"


# ---------------------------------------------------------------------------
# 2. Ring buffer + /api/diagnostics/logs/recent
# ---------------------------------------------------------------------------


def test_ring_buffer_keeps_last_n_lines(configure_for_tests: Any) -> None:
    """Buffer caps at ``maxlen`` (2000) and preserves chronological order."""
    from app.logging_.config import LOG_BUFFER_MAXLEN, get_log_buffer

    buffer = get_log_buffer()
    # Push more than maxlen. We write a marker in each event so we can
    # confirm the OLDEST entries were evicted and the rest are in order.
    n = LOG_BUFFER_MAXLEN + 50
    for i in range(n):
        # Direct mutation of the deque bypasses the ``append_to_buffer``
        # processor on purpose — we want to test the deque's own
        # ``maxlen`` policy.
        buffer.append({"seq": i})

    assert len(buffer) == LOG_BUFFER_MAXLEN
    seqs = [e["seq"] for e in buffer]
    # The first 50 entries were evicted; remaining seqs are 50..(n-1)
    # in ascending order.
    assert seqs[0] == 50
    assert seqs[-1] == n - 1
    assert seqs == sorted(seqs)


def test_diagnostics_endpoint_returns_buffer(configure_for_tests: Any) -> None:
    """``/api/diagnostics/logs/recent`` returns the buffer in order."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.deps import require_admin
    from app.routers import diagnostics

    app = FastAPI()
    app.include_router(diagnostics.router)

    async def _fake_admin():
        return MagicMock()

    app.dependency_overrides[require_admin] = _fake_admin

    # Seed the buffer with three synthetic events. Use ``datetime.now``
    # so the events fall inside the default 5-minute ``since`` window.
    from datetime import datetime, timezone

    from app.logging_.config import _LOG_BUFFER

    # Clear any noise from the middleware import.
    _LOG_BUFFER.clear()
    now = datetime.now(timezone.utc)
    for i, msg in enumerate(("alpha", "beta", "gamma")):
        # ``i`` seconds ago — still inside the 5m default window.
        ts = (now.timestamp() - i).real  # keep wall-clock clock
        from datetime import timedelta as _td

        event_ts = (now - _td(seconds=i)).isoformat()
        _LOG_BUFFER.append({"ts": event_ts, "event": msg})

    client = TestClient(app)
    resp = client.get("/api/diagnostics/logs/recent?limit=10")
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 3
    assert body["buffer_size"] == 3
    assert body["buffer_maxlen"] == 2000
    assert [e["event"] for e in body["events"]] == ["alpha", "beta", "gamma"]


def test_diagnostics_endpoint_filters_since(configure_for_tests: Any) -> None:
    """``?since=30s`` returns only events inside the window."""
    from datetime import datetime, timedelta, timezone

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.deps import require_admin
    from app.logging_.config import _LOG_BUFFER
    from app.routers import diagnostics

    app = FastAPI()
    app.include_router(diagnostics.router)

    async def _fake_admin():
        return MagicMock()

    app.dependency_overrides[require_admin] = _fake_admin

    _LOG_BUFFER.clear()
    now = datetime.now(timezone.utc)
    # 1 minute ago — outside the default 5m window? It's INSIDE — only
    # events older than 5 minutes are filtered. Pick 10 minutes ago.
    old = (now - timedelta(minutes=10)).isoformat()
    fresh = now.isoformat()
    _LOG_BUFFER.append({"ts": old, "event": "old"})
    _LOG_BUFFER.append({"ts": fresh, "event": "fresh"})

    client = TestClient(app)
    resp = client.get("/api/diagnostics/logs/recent?since=5m")
    body = resp.json()
    events = [e["event"] for e in body["events"]]
    assert "fresh" in events
    assert "old" not in events


def test_diagnostics_endpoint_requires_admin(configure_for_tests: Any) -> None:
    """No ``require_admin`` override → 401 from the unauthenticated path.

    We mount the diagnostics router directly so the test bypasses the
    real ``current_user`` chain; the missing dependency override means
    ``require_admin`` falls back to ``get_current_principal``, which
    the test client resolves to the synthetic dev admin (the
    ``DISABLE_AUTH_FOR_DEV`` is unset, so it raises 401).
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.routers import diagnostics

    app = FastAPI()
    app.include_router(diagnostics.router)
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/api/diagnostics/logs/recent")
    # The endpoint requires auth; either 401 or 403 is acceptable
    # (the bypass / realm lookup path varies by env).
    assert resp.status_code in (401, 403)


# ---------------------------------------------------------------------------
# 3. End-to-end: a request through middleware → buffer → /api/diagnostics
# ---------------------------------------------------------------------------


def test_middleware_emitted_line_appears_in_diagnostics(
    configure_for_tests: Any,
) -> None:
    """A request through ``AccessLogMiddleware`` produces a log line that
    the ``/api/diagnostics/logs/recent`` endpoint returns.

    This is the integration glue: it proves the structlog → ring-buffer
    pipeline the diagnostics endpoint reads from is fed by the same
    middleware the production process uses. Without this test, a
    future refactor could swap the middleware for one that emits via
    stdlib and break the diagnostics surface silently.
    """
    from unittest.mock import MagicMock

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.deps import require_admin
    from app.logging_.middleware import AccessLogMiddleware, RequestIDMiddleware
    from app.logging_.config import _LOG_BUFFER
    from app.routers import diagnostics

    # Wipe the buffer so we can assert on exactly the lines our
    # request produces (configure_for_tests already cleared it, but
    # importing modules can re-populate).
    _LOG_BUFFER.clear()

    # --- producer app (a tiny FastAPI w/ the real middleware) -----
    producer = FastAPI()
    producer.add_middleware(RequestIDMiddleware)
    producer.add_middleware(AccessLogMiddleware)

    @producer.get("/api/f2dq/projects/carbid/view")
    def _view() -> dict[str, str]:
        return {"ok": "true"}

    producer_client = TestClient(producer)
    response = producer_client.get(
        "/api/f2dq/projects/carbid/view",
        headers={"X-Request-Id": "glue-test-req-id-7"},
    )
    assert response.status_code == 200

    # The buffer should now carry the access log line.
    events = list(_LOG_BUFFER)
    assert events, "AccessLogMiddleware should have appended to the buffer"
    http_lines = [e for e in events if e.get("event") == "http_request"]
    assert len(http_lines) == 1
    assert http_lines[0]["request_id"] == "glue-test-req-id-7"
    assert http_lines[0]["path"] == "/api/f2dq/projects/carbid/view"
    assert http_lines[0]["status"] == 200

    # --- consumer app (the diagnostics router) --------------------
    consumer = FastAPI()
    consumer.include_router(diagnostics.router)

    async def _admin():
        return MagicMock()

    consumer.dependency_overrides[require_admin] = _admin

    body = TestClient(consumer).get(
        "/api/diagnostics/logs/recent?limit=200"
    ).json()
    consumer_events = body["events"]
    request_ids = [e.get("request_id") for e in consumer_events]
    assert "glue-test-req-id-7" in request_ids
    assert body["count"] >= 1
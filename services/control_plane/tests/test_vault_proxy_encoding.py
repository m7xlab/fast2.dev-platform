"""The Vault UI proxy only asks Vault for encodings it can decode."""
import httpx

from app.routers.vault_proxy import _filter_upstream_request_headers


def test_browser_encodings_are_replaced_with_gzip():
    headers = httpx.Headers({"Accept-Encoding": "gzip, deflate, br, zstd", "Host": "data.example.com",
                             "Cookie": "session=1", "Connection": "keep-alive"})
    out = _filter_upstream_request_headers(headers)
    assert out["Accept-Encoding"] == "gzip"
    assert "accept-encoding" not in {k for k in out if k != "Accept-Encoding"}
    assert out["cookie"] == "session=1"
    assert not any(k.lower() in ("host", "connection") for k in out)


def test_gzip_is_asked_for_even_when_the_browser_sends_nothing():
    assert _filter_upstream_request_headers(httpx.Headers({}))["Accept-Encoding"] == "gzip"

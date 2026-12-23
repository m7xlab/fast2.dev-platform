"""Avatar URL fetch: only public HTTPS addresses, and the request goes to the checked address."""
from __future__ import annotations

import asyncio
import socket

import pytest

from app.routers import avatar


def _resolves_to(monkeypatch, *ips):
    def fake(host, port, *a, **k):
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, 0, 0, "", (ip, 0)) for ip in ips]
    monkeypatch.setattr(avatar.socket, "getaddrinfo", fake)


@pytest.mark.parametrize("ip", ["10.0.0.5", "169.254.169.254", "192.168.1.1", "::1", "fd00::1"])
def test_private_addresses_are_refused(monkeypatch, ip):
    _resolves_to(monkeypatch, ip)
    assert avatar._resolve_public_ip("https://img.example.com/a.png")[0] is None


def test_any_private_address_in_the_answer_is_refused(monkeypatch):
    _resolves_to(monkeypatch, "93.184.216.34", "10.0.0.5")
    assert avatar._resolve_public_ip("https://img.example.com/a.png")[0] is None


@pytest.mark.parametrize("url", ["http://img.example.com/a.png", "https://img.example.com:99999/a.png", "https:///a.png"])
def test_invalid_urls_are_refused(url):
    assert avatar._resolve_public_ip(url)[0] is None


def test_public_address_is_returned(monkeypatch):
    _resolves_to(monkeypatch, "93.184.216.34")
    assert avatar._resolve_public_ip("https://img.example.com/a.png") == ("93.184.216.34", "")


class _Recorder:
    calls: list = []

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, headers=None, extensions=None):
        _Recorder.calls.append((url, headers, extensions))
        raise avatar.httpx.ConnectError("stop")


@pytest.mark.parametrize(
    "ip,url,expected",
    [
        ("93.184.216.34", "https://img.example.com/a.png?s=1", "https://93.184.216.34/a.png?s=1"),
        ("2606:2800:220:1::1", "https://img.example.com:8443/a.png", "https://[2606:2800:220:1::1]:8443/a.png"),
    ],
)
def test_request_is_pinned_to_the_checked_address(monkeypatch, ip, url, expected):
    _resolves_to(monkeypatch, ip)
    _Recorder.calls = []
    monkeypatch.setattr(avatar.httpx, "AsyncClient", _Recorder)
    with pytest.raises(avatar.HTTPException) as exc:
        asyncio.run(avatar.upload_avatar_from_url(avatar._AvatarUrlPayload(url=url), principal=None, user=None, db=None))
    assert exc.value.status_code == 502 and exc.value.detail == "could not fetch the image"
    pinned, headers, extensions = _Recorder.calls[0]
    assert pinned == expected
    assert headers["Host"] == url.split("/")[2]
    assert extensions == {"sni_hostname": "img.example.com"}

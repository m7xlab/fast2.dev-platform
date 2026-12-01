"""Phase 3 checks the NS delegation on public DNS (DNS-over-HTTPS), not the local resolver."""
from __future__ import annotations

import requests

from cli import dns_check


class _Resp:
    def __init__(self, payload):
        self._p = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._p


def test_reads_ns_answers(monkeypatch):
    payload = {"Answer": [{"type": 2, "data": "NS-Cloud-B1.googledomains.com."},
                          {"type": 2, "data": "ns-cloud-b2.googledomains.com."},
                          {"type": 5, "data": "ignored.example."}]}
    monkeypatch.setattr(dns_check.requests, "get", lambda *a, **k: _Resp(payload))
    assert dns_check.public_nameservers("x.example.com") == {"ns-cloud-b1.googledomains.com", "ns-cloud-b2.googledomains.com"}


def test_falls_back_to_second_resolver_and_none_when_all_fail(monkeypatch):
    calls = []

    def boom(url, **k):
        calls.append(url)
        raise requests.ConnectionError("down")

    monkeypatch.setattr(dns_check.requests, "get", boom)
    assert dns_check.public_nameservers("x.example.com") is None
    assert len(calls) == 2


def test_match_requires_every_expected_nameserver():
    seen = {"ns-cloud-b1.googledomains.com", "ns-cloud-b2.googledomains.com"}
    assert dns_check.nameservers_match(seen, ["ns-cloud-b1.googledomains.com.", "NS-CLOUD-B2.googledomains.com."])
    assert not dns_check.nameservers_match(seen, ["ns-cloud-b1.googledomains.com.", "ns-cloud-b3.googledomains.com."])
    assert not dns_check.nameservers_match(seen, [])

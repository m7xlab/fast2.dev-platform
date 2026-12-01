"""Check an NS delegation on public DNS over HTTPS, so local resolver caches cannot hide it."""
from __future__ import annotations

import requests

RESOLVERS = (
    ("https://dns.google/resolve", {}),
    ("https://cloudflare-dns.com/dns-query", {"accept": "application/dns-json"}),
)


def public_nameservers(name: str, timeout: float = 8.0) -> set[str] | None:
    """NS records for `name` as public resolvers see them; None if no resolver answered."""
    for url, headers in RESOLVERS:
        try:
            r = requests.get(url, params={"name": name, "type": "NS"}, headers=headers, timeout=timeout)
            r.raise_for_status()
            answers = r.json().get("Answer") or []
        except (requests.RequestException, ValueError):
            continue
        return {a["data"].rstrip(".").lower() for a in answers if a.get("type") == 2 and a.get("data")}
    return None


def nameservers_match(seen: set[str], expected: list[str]) -> bool:
    want = {n.strip().rstrip(".").lower() for n in expected if n.strip()}
    return bool(want) and want <= seen

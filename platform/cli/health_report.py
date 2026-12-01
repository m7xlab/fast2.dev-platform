"""Platform health report: shown at the end of the wizard and by ``cli.py --check``.

✅ ready   ⏳ still settling (certificates, DNS) — not a failure, re-check later   ❌ broken
Reads the cluster only; changes nothing.
"""
from __future__ import annotations

import re
import socket
import ssl
import time
import urllib.error
import urllib.request
from typing import Callable

from utils import readiness as r

OK, WAIT, BAD = "✅", "⏳", "❌"


def _namespaces(kc: str, wanted: list[str]) -> list[str]:
    present = {n["metadata"]["name"] for n in r.items(["get", "ns"], kc)}
    return [ns for ns in wanted if ns in present]


def _namespace_rows(kc: str, namespaces: list[str]) -> list[tuple[str, str, str]]:
    rows, now = [], time.time()
    for ns in namespaces:
        failures = r._pod_failures(ns, kc, now)
        es_waiting, es_failing = r._external_secret_status(ns, kc, now)
        pending = r._workload_status(ns, kc) + es_waiting
        if failures or es_failing:
            detail = (failures + es_failing)[0].splitlines()[0]
            rows.append((BAD, ns, detail))
        elif pending:
            rows.append((WAIT, ns, "not ready: " + ", ".join(pending[:3])))
        else:
            rows.append((OK, ns, "all workloads ready"))
    return rows


def _certificate_rows(kc: str) -> list[tuple[str, str, str]]:
    rows = []
    for cert in r.items(["get", "certificates.cert-manager.io", "-A"], kc):
        name = f"{cert['metadata']['namespace']}/{cert['metadata']['name']}"
        cond = r.condition(cert, "Ready") or {}
        if cond.get("status") == "True":
            rows.append((OK, name, "certificate issued"))
        else:
            rows.append((WAIT, name, (cond.get("message") or "being issued")[:120]))
    return rows


def _hosts(kc: str) -> list[str]:
    hosts = set()
    for ing in r.items(["get", "ingress", "-A"], kc):
        for rule in (ing.get("spec") or {}).get("rules") or []:
            if rule.get("host"):
                hosts.add(rule["host"])
    for route in r.items(["get", "ingressroutes.traefik.io", "-A"], kc):
        for rt in (route.get("spec") or {}).get("routes") or []:
            hosts.update(re.findall(r"Host\(`([^`]+)`\)", rt.get("match", "")))
    return sorted(hosts)


def _https_row(host: str) -> tuple[str, str, str]:
    try:
        socket.gethostbyname(host)
    except OSError:
        return WAIT, host, "DNS not resolving yet"
    url = f"https://{host}/"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=15) as resp:
            code = resp.status
    except urllib.error.HTTPError as e:
        code = e.code
    except urllib.error.URLError as e:
        if isinstance(e.reason, ssl.SSLError):
            return WAIT, host, "TLS certificate not trusted yet"
        return BAD, host, f"unreachable: {e.reason}"
    except (TimeoutError, OSError) as e:
        return BAD, host, f"unreachable: {e}"
    if code >= 500:
        return BAD, host, f"HTTP {code}"
    return OK, host, f"HTTPS {code}"


def build_report(kc: str, namespaces: list[str]) -> dict[str, list[tuple[str, str, str]]]:
    return {
        "Services": _namespace_rows(kc, _namespaces(kc, namespaces)),
        "Certificates": _certificate_rows(kc),
        "Endpoints": [_https_row(h) for h in _hosts(kc)],
    }


def print_report(kc: str, namespaces: list[str], echo: Callable[[str], None] = print) -> bool:
    """Print the report; True when nothing is broken (⏳ items are fine)."""
    report = build_report(kc, namespaces)
    echo("\n🩺 PLATFORM HEALTH")
    echo("=" * 60)
    counts = {OK: 0, WAIT: 0, BAD: 0}
    for section, rows in report.items():
        if not rows:
            continue
        echo(f"\n{section}:")
        for mark, name, detail in rows:
            counts[mark] += 1
            echo(f"  {mark} {name:<45} {detail}")
    echo("")
    echo(f"{OK} {counts[OK]} ready   {WAIT} {counts[WAIT]} settling   {BAD} {counts[BAD]} broken")
    if counts[WAIT]:
        echo("⏳ items need no action: certificates and DNS can take from minutes to hours.")
        echo("   Re-check any time with: f2dev check")
    return counts[BAD] == 0

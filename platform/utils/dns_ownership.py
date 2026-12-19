"""external-dns TXT ownership records: move them to the prefixed name format.

external-dns marks the records it owns with a TXT record. Without a prefix the TXT
name for ``host.zone`` is ``a-host.zone``; for the zone apex that name falls outside
the zone, so the apex record is never owned and never updated. With
``TXT_PREFIX`` the TXT name is ``extdns-a.host.zone``, which stays inside the zone.

Changing the prefix makes external-dns look for ownership under the new names; it
skips records it cannot prove it owns. ``plan_ownership_records`` lists the new TXT
records to create so existing records stay managed:

* a copy of every old-format TXT record owned by ``owner``;
* an ownership record for the zone apex when an ingress or service asks for it and
  it has no ownership record (it could never get one before). Other records without
  an owner, and records that another owner holds, are left alone.
"""
from __future__ import annotations

import json
import logging
import subprocess
from dataclasses import dataclass

import requests

logger = logging.getLogger(__name__)

TXT_PREFIX = "extdns-%{record_type}."
RECORD_TYPES = ("a", "aaaa", "cname", "ns", "mx", "srv", "txt", "caa", "ptr", "ds")


@dataclass(frozen=True)
class Record:
    name: str
    type: str
    value: str = ""


def _fqdn(name: str) -> str:
    return name.rstrip(".").lower()


def new_txt_name(host: str, record_type: str) -> str:
    """TXT name external-dns uses with ``TXT_PREFIX`` (mirrors ``AffixNameMapper.ToTXTName``)."""
    prefix = TXT_PREFIX.replace("%{record_type}", record_type.lower())
    first, _, rest = _fqdn(host).partition(".")
    return f"{prefix}{first}.{rest}" if rest else f"{prefix}{first}"


def old_txt_target(txt_name: str) -> tuple[str, str] | None:
    """``(host, record_type)`` for an old-format TXT name such as ``a-host.zone``."""
    first, _, rest = _fqdn(txt_name).partition(".")
    record_type, dash, host_label = first.partition("-")
    if not dash or record_type not in RECORD_TYPES or not host_label:
        return None
    return (f"{host_label}.{rest}" if rest else host_label), record_type


def ownership_labels(value: str) -> dict[str, str]:
    text = value.strip().strip('"')
    if not text.startswith("heritage=external-dns"):
        return {}
    return dict(part.split("=", 1) for part in text.split(",") if "=" in part)


def ownership_value(owner: str, resource: str) -> str:
    return f"heritage=external-dns,external-dns/owner={owner},external-dns/resource={resource}"


def _in_domains(host: str, domains: list[str] | None) -> bool:
    if not domains:
        return True
    return any(host == d or host.endswith(f".{d}") for d in map(_fqdn, domains))


def plan_ownership_records(records: list[Record], wanted: dict[str, str], owner: str,
                           domains: list[str] | None = None, apex: str = "") -> list[Record]:
    """TXT records to create. ``wanted`` maps host to the resource that asks for it;
    ``domains`` limits the plan to the external-dns domain filters; ``apex`` is the zone name."""
    names = {(_fqdn(r.name), r.type.upper()) for r in records}
    owned = set()
    plan: dict[str, Record] = {}
    for record in records:
        if record.type.upper() != "TXT":
            continue
        labels = ownership_labels(record.value)
        target = old_txt_target(record.name)
        if not target or not labels:
            continue
        host, record_type = target
        owned.add((host, record_type.upper()))
        if labels.get("external-dns/owner") != owner or not _in_domains(host, domains):
            continue
        name = new_txt_name(host, record_type)
        if (name, "TXT") not in names:
            plan[name] = Record(name, "TXT", record.value.strip().strip('"'))
    for record in records:
        host, record_type = _fqdn(record.name), record.type.upper()
        if (host != _fqdn(apex) or record_type not in ("A", "AAAA", "CNAME") or (host, record_type) in owned
                or host not in wanted or not _in_domains(host, domains)):
            continue
        name = new_txt_name(host, record_type)
        if (name, "TXT") not in names and name not in plan:
            plan[name] = Record(name, "TXT", ownership_value(owner, wanted[host]))
    return sorted(plan.values(), key=lambda r: r.name)


def wanted_hosts(kubeconfig: str | None) -> dict[str, str]:
    """Hosts that ingresses and annotated services ask external-dns for."""
    wanted: dict[str, str] = {}
    for kind in ("ingress", "service"):
        cmd = ["kubectl", "get", kind, "-A", "-o", "json"]
        if kubeconfig:
            cmd += ["--kubeconfig", kubeconfig]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            raise RuntimeError(f"kubectl get {kind}: {result.stderr.strip()}")
        for item in json.loads(result.stdout).get("items", []):
            meta = item["metadata"]
            resource = f"{kind}/{meta['namespace']}/{meta['name']}"
            hosts = (meta.get("annotations") or {}).get("external-dns.alpha.kubernetes.io/hostname", "")
            names = [h.strip() for h in hosts.split(",") if h.strip()]
            if kind == "ingress":
                names += [rule["host"] for rule in item["spec"].get("rules", []) if rule.get("host")]
            for host in names:
                wanted.setdefault(_fqdn(host), resource)
    return wanted


class GoogleCloudDns:
    def __init__(self, project: str, domain: str):
        self.project = project
        zones = self._gcloud(["dns", "managed-zones", "list"])
        matches = [z for z in zones if _in_domains(_fqdn(domain), [z["dnsName"]])]
        if not matches:
            raise RuntimeError(f"no Cloud DNS zone for {domain} in {project}")
        best = max(matches, key=lambda z: len(z["dnsName"]))
        self.zone, self.apex = best["name"], _fqdn(best["dnsName"])

    def _gcloud(self, args: list[str]):
        result = subprocess.run(["gcloud", *args, f"--project={self.project}", "--format=json"],
                                capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            raise RuntimeError(f"gcloud {' '.join(args[:3])}: {result.stderr.strip()}")
        return json.loads(result.stdout or "[]")

    def records(self) -> list[Record]:
        return [Record(r["name"], r["type"], " ".join(r.get("rrdatas", [])))
                for r in self._gcloud(["dns", "record-sets", "list", f"--zone={self.zone}"])]

    def create_txt(self, record: Record) -> None:
        # The value contains commas; ^~^ makes gcloud split the list on "~" instead of ",".
        if "~" in record.value:
            raise ValueError(f"TXT value for {record.name} contains '~', which gcloud would split: {record.value}")
        self._gcloud(["dns", "record-sets", "create", f"{record.name}.", "--type=TXT", "--ttl=300",
                      f"--rrdatas=^~^\"{record.value}\"", f"--zone={self.zone}"])


class CloudflareDns:
    API = "https://api.cloudflare.com/client/v4"

    def __init__(self, token: str, domain: str):
        self.headers = {"Authorization": f"Bearer {token}"}
        labels = _fqdn(domain).split(".")
        for i in range(len(labels) - 1):
            found = self._get("/zones", {"name": ".".join(labels[i:])})
            if found:
                self.zone, self.apex = found[0]["id"], _fqdn(found[0]["name"])
                return
        raise RuntimeError(f"no Cloudflare zone for {domain}")

    def _get(self, path: str, params: dict) -> list:
        items, page = [], 1
        while True:
            reply = requests.get(f"{self.API}{path}", headers=self.headers,
                                 params={**params, "page": page, "per_page": 100}, timeout=30)
            reply.raise_for_status()
            body = reply.json()
            items += body["result"]
            if page >= body.get("result_info", {}).get("total_pages", 1):
                return items
            page += 1

    def records(self) -> list[Record]:
        return [Record(r["name"], r["type"], r.get("content", "")) for r in self._get(f"/zones/{self.zone}/dns_records", {})]

    def create_txt(self, record: Record) -> None:
        reply = requests.post(f"{self.API}/zones/{self.zone}/dns_records", headers=self.headers, timeout=30,
                              json={"type": "TXT", "name": record.name, "content": f'"{record.value}"', "ttl": 1})
        reply.raise_for_status()


def migrate(dns, wanted: dict[str, str], owner: str, domains: list[str] | None = None,
            log=logger.info) -> list[Record]:
    """Create the missing prefixed ownership records; returns what was created."""
    plan = plan_ownership_records(dns.records(), wanted, owner, domains, dns.apex)
    for record in plan:
        dns.create_txt(record)
        log(f"external-dns ownership record created: {record.name}")
    return plan

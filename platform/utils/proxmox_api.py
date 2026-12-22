"""Read-only Proxmox VE API calls used by the installer wizard.

The wizard offers only values that exist on the user's Proxmox: online hosts, storages
with the right content type, bridges, and free VM IDs.
"""
from __future__ import annotations

from dataclasses import dataclass

import requests
import urllib3


class ProxmoxApiError(RuntimeError):
    """The Proxmox API could not be reached or refused the request."""


@dataclass(frozen=True)
class Storage:
    name: str
    content: frozenset[str]
    shared: bool
    avail_gb: int


class ProxmoxApi:
    def __init__(self, url: str, token_id: str, token_secret: str, verify_tls: bool = False,
                 timeout: int = 15) -> None:
        base = url.strip().rstrip("/")
        if base.endswith("/api2/json"):
            base = base[: -len("/api2/json")]
        self.base = f"{base}/api2/json"
        self.verify = verify_tls
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"PVEAPIToken={token_id}={token_secret}"
        if not verify_tls:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    def _get(self, path: str, **params) -> list | dict:
        try:
            resp = self.session.get(f"{self.base}{path}", params=params or None,
                                    verify=self.verify, timeout=self.timeout)
        except requests.exceptions.SSLError as exc:
            raise ProxmoxApiError(
                f"The Proxmox certificate at {self.base} is not trusted. If Proxmox uses its own "
                "self-signed certificate, answer 'No, self-signed' to the certificate question.") from exc
        except requests.RequestException as exc:
            raise ProxmoxApiError(f"Cannot reach the Proxmox API at {self.base}: {exc.__class__.__name__}") from exc
        if resp.status_code == 401:
            raise ProxmoxApiError("The Proxmox API rejected the token (401). Check the token ID and secret.")
        if resp.status_code == 403:
            raise ProxmoxApiError(f"The token is not allowed to read {path} (403). Check the token's role.")
        if not resp.ok:
            raise ProxmoxApiError(f"Proxmox API {path} returned {resp.status_code}")
        return resp.json().get("data")

    def version(self) -> str:
        return str(self._get("/version").get("version", ""))

    def online_hosts(self) -> list[str]:
        return sorted(n["node"] for n in self._get("/nodes") if n.get("status") == "online")

    def storages(self, host: str, content: str) -> list[Storage]:
        """Enabled storages on ``host`` that accept ``content`` (iso, images, import...)."""
        items = self._get(f"/nodes/{host}/storage", content=content, enabled=1)
        return sorted(
            (Storage(name=s["storage"], content=frozenset(str(s.get("content", "")).split(",")),
                     shared=bool(s.get("shared")), avail_gb=int(s.get("avail", 0)) // 2**30)
             for s in items if s.get("active", 1)),
            key=lambda s: s.name,
        )

    def common_storages(self, hosts: list[str], content: str) -> list[Storage]:
        """Storages that accept ``content`` on every host in ``hosts``."""
        per_host = [{s.name: s for s in self.storages(h, content)} for h in hosts]
        if not per_host:
            return []
        names = set(per_host[0]).intersection(*per_host[1:])
        return sorted((per_host[0][n] for n in names), key=lambda s: s.name)

    def bridges(self, host: str) -> list[str]:
        return sorted(i["iface"] for i in self._get(f"/nodes/{host}/network", type="any_bridge"))

    def next_vmid(self) -> int:
        return int(self._get("/cluster/nextid"))

    def used_vmids(self) -> set[int]:
        return {int(r["vmid"]) for r in self._get("/cluster/resources", type="vm") if "vmid" in r}

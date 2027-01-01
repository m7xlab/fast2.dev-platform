"""Bring an existing Keycloak realm up to the rendered realm template.

Keycloak imports the realm only when it does not exist yet. On upgrade this adds what newer
templates define: missing clients, missing protocol mappers on existing clients, missing
groups and subgroups, missing group attributes, missing realm and client roles, and
missing group role mappings. Nothing is deleted and existing
values (client secrets, attribute values, user data) are never overwritten.
"""
from __future__ import annotations

import logging
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

TIMEOUT = 30
READY_WAIT_S = 300
RETRY_INTERVAL_S = 5
RETRY_STATUS = {502, 503, 504}


class KeycloakAdmin:
    def __init__(self, base_url: str, realm: str, username: str, password: str, session=None):
        self.base_url = base_url.rstrip("/")
        self.realm = realm
        self.session = session or requests.Session()
        response = self._token(username, password)
        self.session.headers["Authorization"] = f"Bearer {response.json()['access_token']}"

    def _token(self, username: str, password: str, wait_s: int = READY_WAIT_S):
        """Request an admin token, waiting while Keycloak or its ingress is still starting.

        Right after a rollout the pod can be Ready before the ingress routes to it, so the
        proxy answers 502/503/504 for a short time."""
        deadline = time.monotonic() + wait_s
        while True:
            response = self.session.post(
                f"{self.base_url}/realms/master/protocol/openid-connect/token",
                data={"grant_type": "password", "client_id": "admin-cli",
                      "username": username, "password": password},
                timeout=TIMEOUT,
            )
            if response.status_code not in RETRY_STATUS or time.monotonic() >= deadline:
                response.raise_for_status()
                return response
            logger.info(f"Keycloak at {self.base_url} is not ready yet (HTTP {response.status_code}); retrying")
            time.sleep(RETRY_INTERVAL_S)

    def _url(self, path: str) -> str:
        return f"{self.base_url}/admin/realms/{quote(self.realm)}{path}"

    def get(self, path: str, params=None):
        response = self.session.get(self._url(path), params=params, timeout=TIMEOUT)
        response.raise_for_status()
        return response.json()

    def post(self, path: str, body) -> str | None:
        response = self.session.post(self._url(path), json=body, timeout=TIMEOUT)
        response.raise_for_status()
        location = response.headers.get("Location", "")
        return location.rsplit("/", 1)[-1] if location else None

    def put(self, path: str, body: dict) -> None:
        response = self.session.put(self._url(path), json=body, timeout=TIMEOUT)
        response.raise_for_status()

    def realm_settings(self, name: str) -> dict:
        response = self.session.get(f"{self.base_url}/admin/realms/{quote(name)}", timeout=TIMEOUT)
        response.raise_for_status()
        return response.json()

    def update_realm_settings(self, name: str, body: dict) -> None:
        response = self.session.put(f"{self.base_url}/admin/realms/{quote(name)}", json=body, timeout=TIMEOUT)
        response.raise_for_status()

    def clients(self) -> list[dict]:
        return self.get("/clients")

    def create_client(self, client: dict) -> None:
        self.post("/clients", client)

    def protocol_mappers(self, client_uuid: str) -> list[dict]:
        return self.get(f"/clients/{client_uuid}/protocol-mappers/models")

    def create_protocol_mapper(self, client_uuid: str, mapper: dict) -> None:
        self.post(f"/clients/{client_uuid}/protocol-mappers/models", mapper)

    def groups(self) -> list[dict]:
        return self.get("/groups", params={"briefRepresentation": "false", "max": 1000})

    def children(self, group_id: str) -> list[dict]:
        return self.get(f"/groups/{group_id}/children", params={"briefRepresentation": "false", "max": 1000})

    def group(self, group_id: str) -> dict:
        return self.get(f"/groups/{group_id}")

    def create_group(self, group: dict, parent_id: str | None) -> str | None:
        path = f"/groups/{parent_id}/children" if parent_id else "/groups"
        return self.post(path, group)

    def update_group(self, group_id: str, group: dict) -> None:
        self.put(f"/groups/{group_id}", group)

    def realm_roles(self) -> list[dict]:
        return self.get("/roles", params={"max": 1000})

    def create_realm_role(self, role: dict) -> None:
        self.post("/roles", role)

    def client_roles(self, client_uuid: str) -> list[dict]:
        return self.get(f"/clients/{client_uuid}/roles", params={"max": 1000})

    def create_client_role(self, client_uuid: str, role: dict) -> None:
        self.post(f"/clients/{client_uuid}/roles", role)

    def add_realm_role_composites(self, name: str, roles: list[dict]) -> None:
        self.post(f"/roles/{quote(name)}/composites", roles)

    def add_client_role_composites(self, client_uuid: str, name: str, roles: list[dict]) -> None:
        self.post(f"/clients/{client_uuid}/roles/{quote(name)}/composites", roles)

    def group_role_mappings(self, group_id: str) -> dict:
        return self.get(f"/groups/{group_id}/role-mappings")

    def add_group_realm_roles(self, group_id: str, roles: list[dict]) -> None:
        self.post(f"/groups/{group_id}/role-mappings/realm", roles)

    def add_group_client_roles(self, group_id: str, client_uuid: str, roles: list[dict]) -> None:
        self.post(f"/groups/{group_id}/role-mappings/clients/{client_uuid}", roles)


def _strip_ids(node):
    if isinstance(node, dict):
        return {k: _strip_ids(v) for k, v in node.items() if k != "id"}
    if isinstance(node, list):
        return [_strip_ids(v) for v in node]
    return node


def _reconcile_clients(api, desired: list[dict], changes: list[str]) -> None:
    existing = {c.get("clientId"): c for c in api.clients()}
    for client in desired:
        client_id = client.get("clientId")
        if not client_id:
            continue
        current = existing.get(client_id)
        if current is None:
            api.create_client(_strip_ids(client))
            changes.append(f"client {client_id}")
            continue
        have = {m.get("name") for m in api.protocol_mappers(current["id"])}
        for mapper in client.get("protocolMappers") or []:
            if mapper.get("name") and mapper["name"] not in have:
                api.create_protocol_mapper(current["id"], _strip_ids(mapper))
                changes.append(f"protocol mapper {client_id}/{mapper['name']}")


_ROLE_SKIP = {"id", "containerId", "composites"}


def _role_body(role: dict) -> dict:
    return {k: v for k, v in role.items() if k not in _ROLE_SKIP}


class _Roles:
    """Lazy lookup of live realm and client roles, creating template roles that are missing."""

    def __init__(self, api, realm: dict):
        self.api = api
        roles = realm.get("roles") or {}
        self.template_realm = {r["name"]: r for r in roles.get("realm") or [] if r.get("name")}
        self.template_client = {cid: {r["name"]: r for r in rs or [] if r.get("name")}
                                for cid, rs in (roles.get("client") or {}).items()}
        self._realm = None
        self._clients = None
        self._client_roles: dict[str, dict] = {}

    def client_uuid(self, client_id: str) -> str | None:
        if self._clients is None:
            self._clients = {c.get("clientId"): c.get("id") for c in self.api.clients()}
        return self._clients.get(client_id)

    def realm_role(self, name: str, changes: list[str]) -> dict | None:
        if self._realm is None:
            self._realm = {r["name"]: r for r in self.api.realm_roles()}
        if name not in self._realm and name in self.template_realm:
            self.api.create_realm_role(_role_body(self.template_realm[name]))
            changes.append(f"realm role {name}")
            self._realm = {r["name"]: r for r in self.api.realm_roles()}
            children = self._composites(self.template_realm[name], changes)
            if children:
                self.api.add_realm_role_composites(name, children)
                changes.append(f"realm role composites {name}")
        return self._realm.get(name)

    def client_role(self, client_id: str, name: str, changes: list[str]) -> dict | None:
        uuid = self.client_uuid(client_id)
        if not uuid:
            return None
        if client_id not in self._client_roles:
            self._client_roles[client_id] = {r["name"]: r for r in self.api.client_roles(uuid)}
        live = self._client_roles[client_id]
        template = self.template_client.get(client_id, {})
        if name not in live and name in template:
            self.api.create_client_role(uuid, _role_body(template[name]))
            changes.append(f"client role {client_id}/{name}")
            live = self._client_roles[client_id] = {r["name"]: r for r in self.api.client_roles(uuid)}
            children = self._composites(template[name], changes)
            if children:
                self.api.add_client_role_composites(uuid, name, children)
                changes.append(f"client role composites {client_id}/{name}")
            live = self._client_roles[client_id]
        return live.get(name)

    def _composites(self, role: dict, changes: list[str]) -> list[dict]:
        composites = role.get("composites") or {}
        found = [self.realm_role(n, changes) for n in composites.get("realm") or []]
        for client_id, names in (composites.get("client") or {}).items():
            found.extend(self.client_role(client_id, n, changes) for n in names or [])
        return [r for r in found if r]

    def ensure_all(self, changes: list[str]) -> None:
        for name in self.template_realm:
            self.realm_role(name, changes)
        for client_id, roles in self.template_client.items():
            for name in roles:
                self.client_role(client_id, name, changes)


def _reconcile_group_roles(api, roles: _Roles, group: dict, group_id: str, path: str, changes) -> None:
    realm_wanted = group.get("realmRoles") or []
    client_wanted = {c: r for c, r in (group.get("clientRoles") or {}).items() if r}
    if not realm_wanted and not client_wanted:
        return
    mappings = api.group_role_mappings(group_id) or {}
    have_realm = {r.get("name") for r in mappings.get("realmMappings") or []}
    add = [roles.realm_role(n, changes) for n in realm_wanted if n not in have_realm]
    add = [r for r in add if r]
    if add:
        api.add_group_realm_roles(group_id, add)
        changes.extend(f"group realm role {path}:{r['name']}" for r in add)
    live_clients = mappings.get("clientMappings") or {}
    for client_id, names in client_wanted.items():
        have = {r.get("name") for r in (live_clients.get(client_id) or {}).get("mappings") or []}
        add = [roles.client_role(client_id, n, changes) for n in names if n not in have]
        add = [r for r in add if r]
        if add:
            api.add_group_client_roles(group_id, roles.client_uuid(client_id), add)
            changes.extend(f"group client role {path}:{client_id}/{r['name']}" for r in add)


def _reconcile_groups(api, desired: list[dict], current: list[dict], parent_id, prefix, changes,
                      roles: _Roles) -> None:
    by_name = {g.get("name"): g for g in current}
    for group in desired:
        name = group.get("name")
        if not name:
            continue
        path = f"{prefix}/{name}"
        found = by_name.get(name)
        if found is None:
            body = {k: v for k, v in _strip_ids(group).items()
                    if k not in ("subGroups", "realmRoles", "clientRoles")}
            group_id = api.create_group(body, parent_id)
            changes.append(f"group {path}")
            if not group_id:
                siblings = api.children(parent_id) if parent_id else api.groups()
                group_id = next((g["id"] for g in siblings if g.get("name") == name), None)
            children = []
        else:
            group_id = found["id"]
            missing = {k: v for k, v in (group.get("attributes") or {}).items()
                       if k not in (found.get("attributes") or {})}
            if missing:
                full = api.group(group_id)
                attributes = dict(full.get("attributes") or {})
                for key, value in missing.items():
                    attributes.setdefault(key, value)
                full["attributes"] = attributes
                api.update_group(group_id, full)
                changes.extend(f"group attribute {path}:{key}" for key in sorted(missing))
            children = found.get("subGroups") or []
            if group.get("subGroups") and not children and found.get("subGroupCount", 1):
                children = api.children(group_id)
        if group_id:
            _reconcile_group_roles(api, roles, group, group_id, path, changes)
        if group.get("subGroups") and group_id:
            _reconcile_groups(api, group["subGroups"], children, group_id, path, changes, roles)


MAX_LOGIN_FAILURES = 10
SECURITY_SETTINGS = {
    "bruteForceProtected": True,
    "eventsEnabled": True,
    "adminEventsEnabled": True,
    "adminEventsDetailsEnabled": True,
}


def harden_realm(api, name: str, changes: list[str]) -> None:
    """Brute-force lockout and audit events on ``name``; only ever tightens."""
    current = api.realm_settings(name)
    update = {k: v for k, v in SECURITY_SETTINGS.items() if current.get(k) != v}
    if int(current.get("failureFactor") or 0) > MAX_LOGIN_FAILURES or not current.get("failureFactor"):
        update["failureFactor"] = MAX_LOGIN_FAILURES
    if update:
        api.update_realm_settings(name, update)
        changes.append(f"realm {name} security settings {sorted(update)}")


LEGACY_LOGO_MARKERS = ("https://fast2.dev/logo-vertical-light.png", "/api/branding/logo/vertical\"")


def brand_realm(api, realm: dict, changes: list[str]) -> None:
    """Point the login logo at the control plane's branding endpoint.

    Replaces an empty display name, the old fast2.dev-hosted logo and the old
    Appearance snippet (no default fallback); keeps anything else an admin set.
    """
    desired = realm.get("displayNameHtml")
    if not desired:
        return
    current = api.realm_settings(api.realm).get("displayNameHtml") or ""
    if current == desired:
        return
    if current and not any(marker in current for marker in LEGACY_LOGO_MARKERS):
        return
    api.update_realm_settings(api.realm, {"displayNameHtml": desired})
    changes.append(f"realm {api.realm} login logo")


def reconcile_realm(api, realm: dict) -> list[str]:
    """Create what ``realm`` defines but the live realm lacks. Returns a list of changes."""
    changes: list[str] = []
    harden_realm(api, "master", changes)
    harden_realm(api, api.realm, changes)
    brand_realm(api, realm, changes)
    _reconcile_clients(api, realm.get("clients") or [], changes)
    roles = _Roles(api, realm)
    roles.ensure_all(changes)
    _reconcile_groups(api, realm.get("groups") or [], api.groups(), None, "", changes, roles)
    return changes


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def port_forward(kubeconfig: str | None, namespace: str, target: str, remote_port: int,
                 popen=subprocess.Popen, ready_timeout: float = 20.0):
    """Forward a free local port to ``target`` in the cluster; yields the local base URL."""
    local_port = _free_port()
    cmd = ["kubectl", "port-forward", target, f"{local_port}:{remote_port}", "-n", namespace]
    if kubeconfig:
        cmd.extend(["--kubeconfig", kubeconfig])
    errors = tempfile.TemporaryFile()
    process = popen(cmd, stdout=subprocess.DEVNULL, stderr=errors)
    try:
        deadline = time.monotonic() + ready_timeout
        while True:
            if process.poll() is not None:
                errors.seek(0)
                detail = errors.read().decode(errors="replace").strip()
                raise RuntimeError(f"kubectl port-forward to {namespace}/{target} exited: {detail}")
            try:
                with socket.create_connection(("127.0.0.1", local_port), timeout=1):
                    break
            except OSError:
                if time.monotonic() > deadline:
                    raise RuntimeError(f"kubectl port-forward to {namespace}/{target} not ready")
                time.sleep(0.2)
        yield f"http://127.0.0.1:{local_port}"
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
        errors.close()

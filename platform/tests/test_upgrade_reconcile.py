"""Upgrade adds new Vault keys and new Keycloak realm objects without touching existing ones."""
import json
import os
import stat
import subprocess

import pytest

from utils.secret_structure_upgrade import add_missing_secrets, missing_template
from utils.keycloak_realm_reconcile import reconcile_realm

CONFIG = {"customer": "acme", "domain_name": "example.com", "cloud_provider": "gcp"}


def _write(path, data):
    path.write_text(json.dumps(data))
    return path


def test_missing_template_lists_only_absent_leaves():
    template = {"a": {"s": {"x": "random", "y": "random"}}, "b": {"t": {"z": "customer"}}}
    existing = {"a": {"s": {"x": "keep"}}}
    assert missing_template(template, existing) == {"a": {"s": {"y": "random"}}, "b": {"t": {"z": "customer"}}}


def test_add_missing_secrets_generates_new_and_keeps_existing(tmp_path):
    template = _write(tmp_path / "t.json", {
        "svc": {"root": {"password": "random", "user": "admin", "old": "random"}},
        "new": {"conf": {"key": "fernet_random", "host": "domain", "copy": "ref:svc/root/old",
                         "unknown": "smtp_host"}},
    })
    structure = _write(tmp_path / "s.json", {"svc": {"root": {"old": "existing-value", "extra": "EMPTY"}}})

    added = add_missing_secrets(structure, CONFIG, template)
    data = json.loads(structure.read_text())

    assert added == ["new/conf/copy", "new/conf/host", "new/conf/key", "new/conf/unknown",
                     "svc/root/password", "svc/root/user"]
    assert data["svc"]["root"]["old"] == "existing-value"
    assert data["svc"]["root"]["extra"] == "EMPTY"
    assert len(data["svc"]["root"]["password"]) == 32
    assert data["svc"]["root"]["user"] == "admin"
    assert data["new"]["conf"]["host"] == "example.com"
    assert data["new"]["conf"]["copy"] == "existing-value"
    assert data["new"]["conf"]["unknown"] == "EMPTY"
    assert stat.S_IMODE(os.stat(structure).st_mode) == 0o600

    before = structure.read_text()
    assert add_missing_secrets(structure, CONFIG, template) == []
    assert structure.read_text() == before


def test_real_template_merge_is_idempotent(tmp_path):
    structure = _write(tmp_path / "s.json", {})
    assert add_missing_secrets(structure, CONFIG)
    first = structure.read_text()
    assert add_missing_secrets(structure, CONFIG) == []
    assert structure.read_text() == first


def test_phase_2_upgrade_adds_new_secrets(monkeypatch, tmp_path):
    from cli import main
    structure = _write(tmp_path / "s.json", {})
    monkeypatch.setattr(main, "vault_structure_path", lambda customer: structure)
    called = {}
    monkeypatch.setattr("utils.secret_structure_upgrade.add_missing_secrets",
                        lambda path, config, answers=None: called.setdefault("path", path) and ["a/b/c"])
    monkeypatch.setattr("utils.secret_structure_upgrade.needed_install_inputs", lambda path: [])
    monkeypatch.setattr("utils.secret_structure_upgrade.empty_leaves", lambda path, paths: [])

    class _State:
        secrets_generated = True
        config = dict(CONFIG)

    cli = main.DeploymentManager.__new__(main.DeploymentManager)
    cli.state = _State()
    main.set_upgrade(True)
    try:
        assert cli.phase_2_secrets() is True
    finally:
        main.set_upgrade(False)
    assert called["path"] == structure

    called.clear()
    assert cli.phase_2_secrets() is True
    assert called == {}


class FakeKeycloak:
    def __init__(self, clients, groups):
        self._clients = clients
        self._groups = groups
        self._mappers = {c["id"]: list(c.pop("protocolMappers", [])) for c in clients}
        self.calls = []
        self._n = 0

    def _id(self):
        self._n += 1
        return f"new-{self._n}"

    realm = "data"

    def realm_settings(self, name):
        from utils.keycloak_realm_reconcile import SECURITY_SETTINGS

        return {**SECURITY_SETTINGS, "failureFactor": 10}

    def update_realm_settings(self, name, body):
        self.calls.append(("realm", name, body))

    def clients(self):
        return [dict(c) for c in self._clients]

    def create_client(self, client):
        self.calls.append(("create_client", client["clientId"]))
        assert "id" not in client
        new = dict(client, id=self._id())
        self._mappers[new["id"]] = list(new.pop("protocolMappers", []))
        self._clients.append(new)

    def protocol_mappers(self, uuid):
        return list(self._mappers[uuid])

    def create_protocol_mapper(self, uuid, mapper):
        self.calls.append(("create_mapper", mapper["name"]))
        self._mappers[uuid].append(mapper)

    def _find(self, gid, groups=None):
        for g in self._groups if groups is None else groups:
            if g["id"] == gid:
                return g
            hit = self._find(gid, g.get("subGroups", []))
            if hit:
                return hit
        return None

    def groups(self):
        return [dict(json.loads(json.dumps(g)), subGroups=[], subGroupCount=len(g.get("subGroups", [])))
                for g in self._groups]

    def children(self, gid):
        return json.loads(json.dumps(self._find(gid).get("subGroups", [])))

    def group(self, gid):
        return json.loads(json.dumps(self._find(gid)))

    def create_group(self, group, parent_id):
        self.calls.append(("create_group", group["name"]))
        new = dict(group, id=self._id(), subGroups=[])
        (self._find(parent_id)["subGroups"] if parent_id else self._groups).append(new)
        return new["id"]

    def update_group(self, gid, group):
        self.calls.append(("update_group", gid))
        self._find(gid)["attributes"] = group["attributes"]


def _live():
    return FakeKeycloak(
        clients=[{"id": "c1", "clientId": "airflow", "secret": "live-secret",
                  "protocolMappers": [{"name": "groups", "config": {"x": "live"}}]}],
        groups=[{"id": "g1", "name": "Platform", "attributes": {"keep": ["live"]}, "subGroups": [
            {"id": "g2", "name": "Administrators", "attributes": {"a": ["live"]}, "subGroups": []}]}],
    )


REALM = {
    "realm": "acme",
    "clients": [
        {"id": "x", "clientId": "airflow", "secret": "template-secret",
         "protocolMappers": [{"id": "m", "name": "groups", "config": {"x": "template"}},
                             {"id": "m2", "name": "email", "config": {}}]},
        {"id": "y", "clientId": "data-mcp-hub", "protocolMappers": [{"id": "m3", "name": "aud"}]},
    ],
    "groups": [{"name": "Platform", "attributes": {"keep": ["template"], "new": ["v"]}, "subGroups": [
        {"name": "Administrators", "attributes": {"a": ["template"], "stackgres_k8s_username": ["admin"]}},
        {"name": "Viewers", "attributes": {"role": ["view"]}}]}],
}


def test_reconcile_creates_missing_and_never_overwrites():
    api = _live()
    changes = reconcile_realm(api, json.loads(json.dumps(REALM)))

    assert ("create_client", "data-mcp-hub") in api.calls
    assert ("create_mapper", "email") in api.calls
    assert ("create_mapper", "groups") not in api.calls
    assert ("create_client", "airflow") not in api.calls
    assert api._clients[0]["secret"] == "live-secret"
    platform = api._groups[0]
    assert platform["attributes"] == {"keep": ["live"], "new": ["v"]}
    admins = platform["subGroups"][0]
    assert admins["attributes"] == {"a": ["live"], "stackgres_k8s_username": ["admin"]}
    assert [g["name"] for g in platform["subGroups"]] == ["Administrators", "Viewers"]
    assert "group /Platform/Viewers" in changes

    api.calls.clear()
    assert reconcile_realm(api, json.loads(json.dumps(REALM))) == []
    assert api.calls == []


def test_idp_deployer_reconciles_only_on_upgrade(monkeypatch, tmp_path):
    from tests.test_keycloak_realm import _deployer
    deployer = _deployer(monkeypatch, tmp_path, {})
    assert deployer.upgrade is False
    deployer.dry_run = False
    deployer.realm_path = str(_write(tmp_path / "realm.json", REALM))
    api = _live()
    import utils.keycloak_realm_reconcile as mod
    seen = {}

    def fake_admin(base_url, realm, user, password):
        seen.update(base_url=base_url, realm=realm)
        return api

    monkeypatch.setattr(mod, "KeycloakAdmin", fake_admin)
    changes = deployer.reconcile_realm("admin", "pw")
    assert seen == {"base_url": "https://login.acme.example.com", "realm": "acme"}
    assert "client data-mcp-hub" in changes


def test_service_parameters_pass_upgrade_to_idp(monkeypatch):
    from cli import main
    cli = main.DeploymentManager.__new__(main.DeploymentManager)

    class _State:
        config = {"customer": "acme", "domain_name": "example.com", "cloud_provider": "gcp"}
        kubeconfig_path = "/tmp/k"

    cli.state = _State()
    cli.dry_run = True
    monkeypatch.setattr(cli, "_get_metadata_collector", lambda: None, raising=False)
    main.set_upgrade(True)
    try:
        params = cli._prepare_service_parameters("9.0_idp_sso_manager", {"chart_version": "1"}, {})
    finally:
        main.set_upgrade(False)
    assert params["upgrade"] is True
    assert "upgrade" not in cli._prepare_service_parameters("8.0_other", {"chart_version": "1"}, {})


def test_install_answers_fill_new_leaves_and_refill_empty(tmp_path):
    import base64
    from utils.secret_structure_upgrade import needed_install_inputs
    template = _write(tmp_path / "t.json", {
        "mail": {"smtp": {"host": "smtp_host", "port": "smtp_port", "password": "smtp_password"}},
        "dw": {"sa": {"email": "data_platform_gcp_sa_email", "key": "data_platform_gcp_sa_secret"}},
        "rs": {"conn": {"user": "redshift_user"}},
    })
    structure = _write(tmp_path / "s.json", {"mail": {"smtp": {"host": "EMPTY", "password": "kept"}}})
    assert needed_install_inputs(structure, template) == [
        "data_platform_sa_json", "redshift_user", "smtp_host", "smtp_port"]

    sa = base64.b64encode(json.dumps({"client_email": "sa@x.iam"}).encode()).decode()
    answers = {"smtp_host": "mail.example.com", "smtp_port": "587", "data_platform_sa_json": sa}
    add_missing_secrets(structure, CONFIG, template, answers=answers)
    data = json.loads(structure.read_text())
    assert data["mail"]["smtp"] == {"host": "mail.example.com", "password": "kept", "port": "587"}
    assert data["dw"]["sa"] == {"email": "sa@x.iam", "key": sa}
    assert data["rs"]["conn"]["user"] == "EMPTY"


def test_upgrade_takes_config_answers_then_prompts_then_lists_empty(monkeypatch, tmp_path, capsys):
    from cli import main
    template = _write(tmp_path / "t.json", {"mail": {"smtp": {
        "host": "smtp_host", "password": "smtp_password", "user": "smtp_username"}}})
    structure = _write(tmp_path / "s.json", {})
    monkeypatch.setattr(main, "vault_structure_path", lambda customer: structure)
    import utils.secret_structure_upgrade as up
    monkeypatch.setattr(up, "TEMPLATE_PATH", template)
    monkeypatch.setattr(up.needed_install_inputs, "__defaults__", (template,))
    monkeypatch.setattr(up.add_missing_secrets, "__defaults__", (template, None))
    asked = []
    monkeypatch.setattr(main, "safe_input", lambda prompt, **kw: asked.append(("plain", prompt)) or "")
    monkeypatch.setattr(main, "safe_input_long_credential",
                        lambda prompt, **kw: asked.append(("hidden", prompt)) or "s3cret")

    class _State:
        config = dict(CONFIG, secrets_smtp_host="mail.example.com")

    cli = main.DeploymentManager.__new__(main.DeploymentManager)
    cli.state = _State()
    cli.non_interactive = False
    assert cli._add_new_template_secrets() is True
    data = json.loads(structure.read_text())["mail"]["smtp"]
    assert data == {"host": "mail.example.com", "password": "s3cret", "user": "EMPTY"}
    assert asked == [("hidden", "Enter SMTP password:"), ("plain", "Enter SMTP username:")]
    out = capsys.readouterr().out
    assert "vault kv patch secret/mail/smtp user=<value>" in out
    assert "s3cret" not in out

    structure.write_text("{}")
    cli.state.config = dict(CONFIG)
    cli.non_interactive = True
    asked.clear()
    assert cli._add_new_template_secrets() is True
    assert asked == []
    out = capsys.readouterr().out
    assert "3 new secret entries are EMPTY" in out
    assert "secret/mail/smtp host=<value>" in out


class RoleKeycloak(FakeKeycloak):
    def __init__(self):
        super().__init__(
            clients=[{"id": "rm", "clientId": "realm-management"}],
            groups=[{"id": "g1", "name": "Admins", "attributes": {}, "subGroups": []}])
        self._realm_roles = [{"id": "r1", "name": "User"}]
        self._client_roles = {"rm": [{"id": "cr1", "name": "view-users"}]}
        self._mappings = {"g1": {"realmMappings": [{"id": "r1", "name": "User"}]}}

    def realm_roles(self):
        return list(self._realm_roles)

    def create_realm_role(self, role):
        self.calls.append(("create_realm_role", role["name"]))
        assert "id" not in role and "composites" not in role
        self._realm_roles.append(dict(role, id=self._id()))

    def client_roles(self, uuid):
        return list(self._client_roles[uuid])

    def create_client_role(self, uuid, role):
        self.calls.append(("create_client_role", role["name"]))
        self._client_roles[uuid].append(dict(role, id=self._id()))

    def add_realm_role_composites(self, name, roles):
        self.calls.append(("composite_realm", name, tuple(r["name"] for r in roles)))
        assert all(r.get("id") for r in roles)

    def add_client_role_composites(self, uuid, name, roles):
        self.calls.append(("composite_client", uuid, name, tuple(r["name"] for r in roles)))
        assert all(r.get("id") for r in roles)

    def group_role_mappings(self, gid):
        return json.loads(json.dumps(self._mappings.get(gid, {})))

    def add_group_realm_roles(self, gid, roles):
        self.calls.append(("map_realm", gid, tuple(r["name"] for r in roles)))
        assert all(r.get("id") for r in roles)
        self._mappings.setdefault(gid, {}).setdefault("realmMappings", []).extend(roles)

    def add_group_client_roles(self, gid, uuid, roles):
        self.calls.append(("map_client", gid, uuid, tuple(r["name"] for r in roles)))
        cm = self._mappings.setdefault(gid, {}).setdefault("clientMappings", {})
        cm.setdefault("realm-management", {"mappings": []})["mappings"].extend(roles)


ROLE_REALM = {
    "realm": "acme",
    "roles": {"realm": [{"id": "t1", "name": "User"}, {"id": "t2", "name": "Admin", "composite": True,
                                                         "composites": {"realm": ["User"],
                                                                       "client": {"realm-management": ["manage-users"]}}}],
              "client": {"realm-management": [{"id": "t3", "name": "view-users"},
                                              {"id": "t4", "name": "manage-users"},
                                              {"id": "t5", "name": "user-admin", "composite": True,
                                               "composites": {"client": {"realm-management": ["view-users"]}}}]}},
    "groups": [
        {"name": "Admins", "realmRoles": ["User", "Admin"],
         "clientRoles": {"realm-management": ["view-users", "manage-users"]}},
        {"name": "Viewers", "realmRoles": ["User"], "clientRoles": {}},
    ],
}


def test_reconcile_adds_missing_roles_and_group_mappings():
    api = RoleKeycloak()
    changes = reconcile_realm(api, json.loads(json.dumps(ROLE_REALM)))
    assert ("create_realm_role", "Admin") in api.calls
    assert ("create_client_role", "manage-users") in api.calls
    assert ("composite_realm", "Admin", ("User", "manage-users")) in api.calls
    assert ("composite_client", "rm", "user-admin", ("view-users",)) in api.calls
    assert "realm role composites Admin" in changes
    assert ("create_realm_role", "User") not in api.calls
    assert ("map_realm", "g1", ("Admin",)) in api.calls
    assert ("map_client", "g1", "rm", ("view-users", "manage-users")) in api.calls
    viewers = next(g for g in api._groups if g["name"] == "Viewers")
    assert "realmRoles" not in viewers
    assert ("map_realm", viewers["id"], ("User",)) in api.calls
    assert "group realm role /Admins:Admin" in changes
    assert "client role realm-management/manage-users" in changes

    api.calls.clear()
    assert reconcile_realm(api, json.loads(json.dumps(ROLE_REALM))) == []
    assert not [c for c in api.calls if c[0] != "create_group"]


def _reconcile_deployer(monkeypatch, tmp_path):
    from tests.test_keycloak_realm import _deployer
    deployer = _deployer(monkeypatch, tmp_path, {})
    deployer.dry_run = False
    deployer.realm_path = str(_write(tmp_path / "realm.json", REALM))
    return deployer


def test_reconcile_falls_back_to_port_forward(monkeypatch, tmp_path):
    import contextlib
    import requests
    import utils.keycloak_realm_reconcile as mod
    deployer = _reconcile_deployer(monkeypatch, tmp_path)
    urls, forwards = [], []

    def fake_admin(base_url, realm, user, password):
        urls.append(base_url)
        if base_url.startswith("https://"):
            raise requests.exceptions.ConnectionError("dns")
        return _live()

    @contextlib.contextmanager
    def fake_forward(kubeconfig, namespace, target, port):
        forwards.append((kubeconfig, namespace, target, port, "open"))
        try:
            yield "http://127.0.0.1:5555"
        finally:
            forwards.append("closed")

    monkeypatch.setattr(mod, "KeycloakAdmin", fake_admin)
    monkeypatch.setattr(mod, "port_forward", fake_forward)
    changes = deployer.reconcile_realm("admin", "pw")
    assert urls == ["https://login.acme.example.com", "http://127.0.0.1:5555"]
    assert forwards[0][1:4] == ("sso-keycloak", "svc/idp-sso-manager-dataplatform-sso", 80)
    assert forwards[-1] == "closed"
    assert "client data-mcp-hub" in changes


def test_reconcile_fails_clearly_when_both_paths_fail(monkeypatch, tmp_path):
    import contextlib
    import requests
    import utils.keycloak_realm_reconcile as mod
    deployer = _reconcile_deployer(monkeypatch, tmp_path)

    def fake_admin(*a):
        raise requests.exceptions.ConnectionError("down")

    @contextlib.contextmanager
    def fake_forward(*a):
        raise RuntimeError("kubectl port-forward exited")
        yield

    monkeypatch.setattr(mod, "KeycloakAdmin", fake_admin)
    monkeypatch.setattr(mod, "port_forward", fake_forward)
    with pytest.raises(RuntimeError, match="Cannot reach Keycloak.*login.acme.example.com.*port-forward"):
        deployer.reconcile_realm("admin", "pw")


def test_port_forward_uses_free_port_and_terminates(monkeypatch):
    import socket
    import utils.keycloak_realm_reconcile as mod
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    port = server.getsockname()[1]
    monkeypatch.setattr(mod, "_free_port", lambda: port)
    seen = {}

    class Proc:
        def __init__(self, cmd, **kw):
            seen["cmd"] = cmd

        def poll(self):
            return None

        def terminate(self):
            seen["terminated"] = True

        def wait(self, timeout):
            return 0

    try:
        with mod.port_forward("/k", "ns", "svc/kc", 8080, popen=Proc) as url:
            assert url == f"http://127.0.0.1:{port}"
    finally:
        server.close()
    assert seen["cmd"] == ["kubectl", "port-forward", "svc/kc", f"{port}:8080", "-n", "ns", "--kubeconfig", "/k"]
    assert seen["terminated"]


def test_port_forward_reports_kubectl_error(monkeypatch):
    import utils.keycloak_realm_reconcile as mod
    seen = {}

    class Proc:
        def __init__(self, cmd, stdout=None, stderr=None):
            seen["stdout"] = stdout
            stderr.write(b"error: services \"kc\" not found")
            stderr.flush()

        def poll(self):
            return 1

        def terminate(self):
            pass

        def wait(self, timeout):
            return 1

    with pytest.raises(RuntimeError, match='not found'):
        with mod.port_forward(None, "ns", "svc/kc", 8080, popen=Proc):
            pass
    assert seen["stdout"] is subprocess.DEVNULL

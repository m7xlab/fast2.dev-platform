"""Keycloak deployer: realm render, platform administrator, SMTP and automatic import."""
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

PLATFORM_DIR = Path(__file__).resolve().parents[1]
REALM_TEMPLATE = PLATFORM_DIR / "charts/infra_services_charts/idp_sso_manager/realm_template.json"


class _NoMetadata:
    def add_deployment_record(self, record):
        pass


def _deployer(monkeypatch, tmp_path, vault):
    monkeypatch.chdir(PLATFORM_DIR)
    spec = importlib.util.spec_from_file_location(
        "idp_sso_deployer", PLATFORM_DIR / "deployers/services/infra_services/9.0_idp_sso_manager.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    secret_file = tmp_path / "acme_customer_vault_structure.json"
    secret_file.write_text(json.dumps(vault))
    monkeypatch.setattr(module, "vault_structure_path", lambda customer: secret_file)
    kubeconfig = tmp_path / "kubeconfig.yaml"
    kubeconfig.write_text("")
    deployer = module.IdpSsoManager(
        chart_version="0.21.31", customer="acme", metadata_collector=_NoMetadata(),
        cloud_provider="self-managed", domain_name="example.com",
        kube_config_path=str(kubeconfig), dry_run=True, platform_environment="development",
    )
    deployer.realm_path = str(tmp_path / "acme_realm.json")
    deployer.values_path = str(tmp_path / "values.yaml")
    return deployer


def _realm(deployer, **extras):
    deployer.render_realm_file(**extras)
    with open(deployer.realm_path) as f:
        return json.load(f)


ADMIN = {"username": "platform-admin", "email": "admin@example.com", "password": 'p"w\\d'}


def test_realm_has_platform_administrator_with_temporary_password(monkeypatch, tmp_path):
    deployer = _deployer(monkeypatch, tmp_path, {"idp-sso": {"platform-admin": ADMIN}})
    realm = _realm(deployer, **deployer._realm_extras())
    admin = realm["users"][0]
    assert admin["username"] == "platform-admin"
    assert admin["credentials"] == [{"type": "password", "value": ADMIN["password"], "temporary": True}]
    assert "/Access Management/Administrators" in admin["groups"]
    assert admin["realmRoles"] == [realm["defaultRole"]["name"]]
    paths = {group["path"] for group in realm["groups"]}
    paths |= {sub["path"] for group in realm["groups"] for sub in group.get("subGroups", [])}
    assert set(admin["groups"]) <= paths
    assert "/Data Platform Access" in admin["groups"]


def test_realm_has_approval_lobby_for_identity_provider_sign_in(monkeypatch, tmp_path):
    realm = _realm(_deployer(monkeypatch, tmp_path, {}))
    access_role = f"{realm['realm']}-access"
    assert access_role in {role["name"] for role in realm["roles"]["realm"]}
    lobby = next(group for group in realm["groups"] if group["path"] == "/Data Platform Access")
    assert lobby["realmRoles"] == [access_role]

    flows = {flow["alias"]: flow for flow in realm["authenticationFlows"]}
    configs = {config["alias"]: config["config"] for config in realm["authenticatorConfig"]}

    def steps(alias):
        return [
            (step.get("authenticator") or step["flowAlias"], step["requirement"], step.get("authenticatorConfig"))
            for step in sorted(flows[alias]["authenticationExecutions"], key=lambda step: step["priority"])
        ]

    assert flows[f"require-{access_role}"]["topLevel"] is True
    assert steps(f"require-{access_role}") == [
        ("deny-unapproved-users", "CONDITIONAL", None),
        ("allow-access-authenticator", "REQUIRED", None),
    ]
    assert steps("deny-unapproved-users") == [
        ("conditional-user-role", "REQUIRED", f"not-{access_role}"),
        ("deny-access-authenticator", "REQUIRED", "pending-approval"),
    ]
    assert configs[f"not-{access_role}"] == {"condUserRole": access_role, "negate": "true"}
    assert configs["pending-approval"]["denyErrorMessage"]

    assert steps("first broker login auto link") == [
        ("idp-review-profile", "REQUIRED", "review profile when missing"),
        ("create or link user", "REQUIRED", None),
    ]
    assert steps("create or link user") == [
        ("idp-create-user-if-unique", "ALTERNATIVE", None),
        ("idp-auto-link", "ALTERNATIVE", None),
    ]
    assert configs["review profile when missing"] == {"update.profile.on.first.login": "missing"}
    assert realm["firstBrokerLoginFlow"] == "first broker login"


@pytest.mark.parametrize("admin", [{}, {"username": "EMPTY", "email": "EMPTY", "password": "EMPTY"}])
def test_realm_without_administrator_keeps_only_service_accounts(monkeypatch, tmp_path, admin):
    deployer = _deployer(monkeypatch, tmp_path, {"idp-sso": {"platform-admin": admin}})
    assert deployer._realm_extras() == {}
    realm = _realm(deployer)
    assert all(user["username"].startswith("service-account-") for user in realm["users"])


def test_realm_ships_no_default_groups_identity_providers_or_parked_clients(monkeypatch, tmp_path):
    realm = _realm(_deployer(monkeypatch, tmp_path, {}))
    assert realm["defaultGroups"] == []
    assert realm["identityProviders"] == []
    assert realm["smtpServer"] == {}
    assert not [c["clientId"] for c in realm["clients"] if "lakekeeper" in c["clientId"]]
    assert "fast2.dev" not in json.dumps([c.get("redirectUris") for c in realm["clients"]])


def test_smtp_settings_reach_the_realm(monkeypatch, tmp_path):
    vault = {"idp-sso": {"smtp-secrets": {
        "smtp_host": "smtp.example.com", "smtp_port": "587",
        "smtp_username": "noreply@example.com", "password": "secret",
    }}}
    deployer = _deployer(monkeypatch, tmp_path, vault)
    smtp = _realm(deployer, **deployer._realm_extras())["smtpServer"]
    assert smtp["host"] == "smtp.example.com" and smtp["port"] == "587"
    assert smtp["from"] == "noreply@example.com"
    assert smtp["auth"] == "true" and smtp["starttls"] == "true" and smtp["ssl"] == "false"


def test_unset_smtp_is_ignored(monkeypatch, tmp_path):
    vault = {"idp-sso": {"smtp-secrets": {"smtp_host": "EMPTY", "smtp_port": "None"}}}
    assert _deployer(monkeypatch, tmp_path, vault)._realm_extras() == {}


def test_values_enable_realm_import_from_the_realm_secret(monkeypatch, tmp_path):
    deployer = _deployer(monkeypatch, tmp_path, {})
    deployer.render_values_file("keycloak", "keycloak", "admin", "replicator", "self-managed")
    with open(deployer.values_path) as f:
        values = yaml.safe_load(f)
    assert values["realm"] == {"import": True, "configFile": "", "existingSecret": "idp-sso-manager-realm"}


def test_vault_template_declares_the_administrator_and_smtp_entries():
    template = json.loads(
        (PLATFORM_DIR / "utils/templates/secret_structure_template/customer_vault_structure.json").read_text()
    )
    assert template["idp-sso"]["platform-admin"] == {
        "username": "platform_admin_username",
        "email": "platform_admin_email",
        "password": "platform_admin_password",
    }
    assert set(template["idp-sso"]["smtp-secrets"]) == {"smtp_host", "smtp_port", "smtp_username", "password"}


ADMIN_TEMPLATE = {"idp-sso": {"platform-admin": {
    "username": "platform_admin_username",
    "email": "platform_admin_email",
    "password": "platform_admin_password",
}}}


def _generate(monkeypatch, tmp_path, username, password=None):
    from utils.customer_secret_manager_operations import CustomerSecretManager

    class _Manager(CustomerSecretManager):
        def __init__(self):
            self._initialized = True
            self.secrets_cache = {}
            self.customer = "acme"
            self.domain_name = "example.com"
            self.platform_admin_username = username
            self.platform_admin_email = "admin@example.com"
            self.platform_admin_password = password

    template = tmp_path / "utils/templates/secret_structure_template/customer_vault_structure.json"
    template.parent.mkdir(parents=True, exist_ok=True)
    template.write_text(json.dumps(ADMIN_TEMPLATE))
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "secrets" / "acme_customer_vault_structure.json"
    return _Manager().create_temp_file(str(out))["idp-sso"]["platform-admin"]


def test_generator_keeps_the_given_administrator_password(monkeypatch, tmp_path):
    admin = _generate(monkeypatch, tmp_path, "platform-admin", "chosen-password")
    assert admin == {"username": "platform-admin", "email": "admin@example.com", "password": "chosen-password"}


def test_generator_creates_a_password_and_keeps_it_on_rerun(monkeypatch, tmp_path):
    first = _generate(monkeypatch, tmp_path, "platform-admin")
    assert first["password"] not in ("", "EMPTY") and len(first["password"]) >= 12
    assert _generate(monkeypatch, tmp_path, "platform-admin")["password"] == first["password"]


def test_generator_leaves_the_administrator_unset_without_a_username(monkeypatch, tmp_path):
    admin = _generate(monkeypatch, tmp_path, None, "ignored")
    assert admin == {"username": "EMPTY", "email": "EMPTY", "password": "EMPTY"}


class _Resp:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body or {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"{self.status_code} error")


class _Session:
    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.headers = {}
        self.calls = 0

    def post(self, *a, **k):
        self.calls += 1
        status = self.statuses.pop(0)
        return _Resp(status, {"access_token": "t"} if status == 200 else None)


def test_admin_token_waits_while_ingress_returns_503(monkeypatch):
    from utils import keycloak_realm_reconcile as kc
    monkeypatch.setattr(kc.time, "sleep", lambda s: None)
    session = _Session([503, 502, 200])
    api = kc.KeycloakAdmin("https://login.example.com", "acme", "admin", "pw", session=session)
    assert session.calls == 3
    assert api.session.headers["Authorization"] == "Bearer t"


def test_admin_token_does_not_retry_wrong_credentials(monkeypatch):
    import pytest
    import requests
    from utils import keycloak_realm_reconcile as kc
    monkeypatch.setattr(kc.time, "sleep", lambda s: pytest.fail("retried a 401"))
    session = _Session([401])
    with pytest.raises(requests.HTTPError):
        kc.KeycloakAdmin("https://login.example.com", "acme", "admin", "pw", session=session)


def test_admin_token_gives_up_after_the_wait(monkeypatch):
    import pytest
    import requests
    from utils import keycloak_realm_reconcile as kc
    clock = iter(range(0, 10_000, 100))
    monkeypatch.setattr(kc.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(kc.time, "sleep", lambda s: None)
    session = _Session([503] * 50)
    with pytest.raises(requests.HTTPError):
        kc.KeycloakAdmin("https://login.example.com", "acme", "admin", "pw", session=session)
    assert session.calls < 10


def _idp_gate(monkeypatch, job_present, vault_ok=True):
    from cli import service_gates as g
    calls = {"waited": False, "vault": []}
    monkeypatch.setattr(g.r, "wait_namespace_converged", lambda *a, **k: None)
    monkeypatch.setattr(g.r, "items", lambda *a, **k: [{"metadata": {"name": "kc-http"},
                                                     "spec": {"clusterIP": "10.0.0.1", "ports": [{"port": 80}]}}])
    monkeypatch.setattr(g.r, "wait_http_ok", lambda *a, **k: None)
    monkeypatch.setattr(g.r, "get_json", lambda args, kc: {"kind": "Job"} if job_present else None)
    monkeypatch.setattr(g.r, "wait_job_complete", lambda *a, **k: calls.__setitem__("waited", True))

    def vault(kc, ns, command):
        calls["vault"].append(command)
        if not vault_ok:
            raise g.r.GateError("vault command failed: No value found at auth/oidc/config")
        return ""
    monkeypatch.setattr(g, "_vault_exec", vault)
    service = type("S", (), {"customer": "acme"})()
    return g, service, calls


def test_idp_gate_waits_for_a_present_oidc_job(monkeypatch):
    g, service, calls = _idp_gate(monkeypatch, job_present=True)
    g._gate_idp_sso(service, "sso-keycloak", "kc", lambda m: None)
    assert calls["waited"] and not calls["vault"]


def test_idp_gate_checks_vault_when_the_oidc_job_was_cleaned_up(monkeypatch):
    g, service, calls = _idp_gate(monkeypatch, job_present=False)
    g._gate_idp_sso(service, "sso-keycloak", "kc", lambda m: None)
    assert not calls["waited"]
    assert "auth/oidc/config" in calls["vault"][0] and "auth/oidc/role/vault-access" in calls["vault"][0]


def test_idp_gate_fails_when_vault_oidc_is_missing(monkeypatch):
    import pytest
    g, service, calls = _idp_gate(monkeypatch, job_present=False, vault_ok=False)
    with pytest.raises(g.r.GateError):
        g._gate_idp_sso(service, "sso-keycloak", "kc", lambda m: None)


class _RealmApi:
    realm = "data"

    def __init__(self, settings):
        self.settings = settings
        self.updates = {}

    def realm_settings(self, name):
        return dict(self.settings[name])

    def update_realm_settings(self, name, body):
        self.updates[name] = body
        self.settings[name].update(body)


def test_realms_get_lockout_and_audit_events():
    from utils import keycloak_realm_reconcile as kc

    api = _RealmApi({
        "master": {"bruteForceProtected": False, "failureFactor": 30, "eventsEnabled": False},
        "data": {"bruteForceProtected": True, "failureFactor": 5, "eventsEnabled": True,
                 "adminEventsEnabled": True, "adminEventsDetailsEnabled": True},
    })
    changes = []
    kc.harden_realm(api, "master", changes)
    kc.harden_realm(api, "data", changes)
    assert api.updates["master"] == {
        "bruteForceProtected": True, "failureFactor": 10, "eventsEnabled": True,
        "adminEventsEnabled": True, "adminEventsDetailsEnabled": True,
    }
    assert "data" not in api.updates
    changes.clear()
    kc.harden_realm(api, "master", changes)
    assert changes == []


def test_login_logo_comes_from_the_control_plane(monkeypatch, tmp_path):
    deployer = _deployer(monkeypatch, tmp_path, {})
    realm = _realm(deployer, **deployer._realm_extras())
    src = f"https://{deployer.customer_root_domain}/api/branding/logo/vertical?fallback=default"
    assert f'src="{src}"' in realm["displayNameHtml"]
    assert "https://fast2.dev/" not in realm["displayNameHtml"]


DESIRED_LOGO = '<img src="https://data.example.com/api/branding/logo/vertical?fallback=default" alt="Data logo">'


@pytest.mark.parametrize("current, updated", [
    ("", True),
    ('<img src="https://fast2.dev/logo-vertical-light.png" alt="Fast2.Dev Logo" style="width: 200px; height: 200px;">', True),
    ('<img src="https://data.example.com/api/branding/logo/vertical" alt="Company Logo">', True),
    (DESIRED_LOGO, False),
    ("<b>Acme</b>", False),
])
def test_login_logo_migration_keeps_custom_display_names(current, updated):
    from utils import keycloak_realm_reconcile as kc

    api = _RealmApi({"data": {"displayNameHtml": current}})
    changes = []
    kc.brand_realm(api, {"displayNameHtml": DESIRED_LOGO}, changes)
    assert ("data" in api.updates) is updated
    if updated:
        assert api.updates["data"] == {"displayNameHtml": DESIRED_LOGO}
        assert changes == ["realm data login logo"]

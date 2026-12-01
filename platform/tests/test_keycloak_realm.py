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
    paths = {sub["path"] for group in realm["groups"] for sub in group.get("subGroups", [])}
    assert set(admin["groups"]) <= paths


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

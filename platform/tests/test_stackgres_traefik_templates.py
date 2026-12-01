"""Traefik dashboard off with metrics kept; StackGres OIDC, ingress and PostgreSQL 17; control-plane StackGres URL."""
import json
from pathlib import Path

import jinja2
import yaml

PLATFORM_DIR = Path(__file__).resolve().parents[1]
SG = "charts/infra_services_charts/stackgres_postgres_db"
CTX = dict(customer="acme", customer_root_domain="acme.example.com", namespace="global-postgresql",
           cloud_provider="gcp", project_id="p", size={}, platform_environment="development")


def _render(path):
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(PLATFORM_DIR)), undefined=jinja2.ChainableUndefined)
    return yaml.safe_load(env.get_template(path).render(CTX))


def test_traefik_dashboard_disabled_metrics_kept():
    text = (PLATFORM_DIR / "charts/infra_services_charts/traefik_lb/template_values.yaml").read_text()
    assert "  # -- Enable the dashboard\n  dashboard: false\n" in text
    assert "    # -- Create an IngressRoute for the dashboard\n    enabled: false\n" in text
    assert "    # -- Create an IngressRoute for the healthcheck probe\n    enabled: true\n" in text
    assert "entryPoint: metrics" in text
    assert "port: 9100" in text


def test_stackgres_operator_uses_keycloak_oidc():
    auth = _render(f"{SG}/template_values.yaml")["authentication"]
    assert auth["type"] == "oidc"
    assert auth["createAdminSecret"] is True
    assert auth["oidc"]["authServerUrl"] == "https://login.acme.example.com/realms/acme"
    assert auth["oidc"]["clientIdSecretRef"] == {"name": "stackgres-oidc", "key": "CLIENT_ID"}
    assert auth["oidc"]["credentialsSecretSecretRef"] == {"name": "stackgres-oidc", "key": "CLIENT_SECRET"}


def test_stackgres_extras_expose_console_and_run_postgres_17():
    manifests = _render(f"{SG}/template_values_extra.yaml")["manifests"]
    by = {(m["kind"], m["metadata"]["name"]): m for m in manifests}
    es = by[("ExternalSecret", "stackgres-oidc")]
    assert es["spec"]["dataFrom"][0]["extract"]["key"] == "global-postgresql/sso-clients-secrets"
    assert by[("ServersTransport", "stackgres-restapi")]["spec"]["insecureSkipVerify"] is True
    assert not any(m["kind"] == "IngressRoute" for m in manifests)
    ingress = by[("Ingress", "stackgres-ui")]
    assert ingress["metadata"]["annotations"]["external-dns.alpha.kubernetes.io/hostname"] == "stackgres.acme.example.com"
    assert ingress["spec"]["ingressClassName"] == "traefik"
    backend = ingress["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]
    assert (backend["name"], backend["port"]["number"]) == ("stackgres-ui", 443)
    svc = by[("Service", "stackgres-ui")]
    assert svc["metadata"]["annotations"]["traefik.ingress.kubernetes.io/service.serversscheme"] == "https"
    assert svc["metadata"]["annotations"]["traefik.ingress.kubernetes.io/service.serverstransport"].endswith(
        "-stackgres-restapi@kubernetescrd")
    assert by[("SGPostgresConfig", "pgconfig-17")]["spec"]["postgresVersion"] == "17"
    cluster = next(m for m in manifests if m["kind"] == "SGCluster")
    assert cluster["spec"]["postgres"]["version"] == "17"
    assert cluster["spec"]["configurations"]["sgPostgresConfig"] == "pgconfig-17"
    assert ("SGPostgresConfig", "pgconfig") not in by
    assert not any(m["kind"] in ("SGBackup", "SGObjectStorage") and "stackgres" in m["metadata"]["name"] for m in manifests)


def test_stackgres_keycloak_client_and_vault_paths():
    vault = json.loads((PLATFORM_DIR / "utils/templates/secret_structure_template/customer_vault_structure.json").read_text())
    assert vault["idp-sso"]["sso-clients-secrets"]["stackgres"]["ClientSecret"] == "random"
    assert vault["global-postgresql"]["sso-clients-secrets"]["CLIENT_ID"] == "ref:idp-sso/sso-clients-secrets/stackgres/ClientID"
    realm = (PLATFORM_DIR / "charts/infra_services_charts/idp_sso_manager/realm_template.json").read_text()
    assert '"clientId": "{{ stackgres_client_id }}"' in realm
    assert '"stackgres_k8s_username"' in realm


def test_control_plane_gets_stackgres_url():
    j2 = (PLATFORM_DIR / "charts/data_services_charts/data_control_plane/template_values.yaml.j2").read_text()
    assert 'adminUrl: "https://stackgres.{{ base }}/"' in j2
    cm = (PLATFORM_DIR / "charts/data_services_charts/data_control_plane/templates/configmap.yaml").read_text()
    assert "STACKGRES_ADMIN_URL" in cm


def test_control_plane_theme_bridge_covers_the_stackgres_host():
    j2 = (PLATFORM_DIR / "charts/data_services_charts/data_control_plane/template_values.yaml.j2").read_text()
    bridge = j2.split("  themeBridge:\n", 1)[1].split("\n\n", 1)[0]
    assert "path: /_f2d/theme-bridge" in bridge
    assert "      - stackgres.{{ base }}" in bridge.splitlines()
    sg_hosts = [rule["host"] for doc in _render(f"{SG}/template_values_extra.yaml")["manifests"] if doc["kind"] == "Ingress" for rule in doc["spec"]["rules"]]
    assert "stackgres.acme.example.com" in sg_hosts

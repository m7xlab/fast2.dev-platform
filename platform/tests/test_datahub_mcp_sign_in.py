"""DataHub MCP server: Keycloak callers are signed in as their own DataHub user."""
from pathlib import Path

import jinja2
import yaml

TEMPLATE = Path(__file__).resolve().parents[1] / "charts/data_services_charts/data_governance/template_values.yaml"


def _manifests() -> list[dict]:
    rendered = jinja2.Template(TEMPLATE.read_text()).render(
        namespace="data-governance",
        keycloak_issuer="https://login.acme.example.com/realms/acme",
        cloud_provider="gcp",
        dns_provider="clouddns",
        ingress_host="datahub.acme.example.com",
        vault_secrets="{}",
        post_deploy=True,
    )
    return [m for m in yaml.safe_load(rendered)["manifests"] if isinstance(m, dict)]


def _named(kind: str, name: str) -> dict:
    return next(m for m in _manifests() if m["kind"] == kind and m["metadata"]["name"] == name)


def test_wrapper_script_is_valid_python_and_verifies_tokens():
    script = _named("ConfigMap", "data-governance-datahub-mcp-fast2dev")["data"]["fast2dev_datahub_mcp.py"]
    compile(script, "fast2dev_datahub_mcp.py", "exec")
    assert 'algorithms=["RS256"]' in script
    assert "audience=AUDIENCE" in script and "issuer=ISSUER" in script
    assert "/auth/generateSessionTokenForUser" in script


def test_server_runs_the_wrapper_with_the_system_credential_from_a_secret():
    pod = _named("Deployment", "data-governance-datahub-mcp")["spec"]["template"]["spec"]
    container = pod["containers"][0]
    assert container["command"] == ["/app/.venv/bin/python", "/opt/fast2dev/fast2dev_datahub_mcp.py"]
    env = {e["name"]: e for e in container["env"]}
    assert env["FAST2DEV_KEYCLOAK_ISSUER"]["value"] == "https://login.acme.example.com/realms/acme"
    assert env["FAST2DEV_MCP_AUDIENCE"]["value"] == "data-mcp-hub-fast2dev-data-platform"
    assert env["DATAHUB_SYSTEM_CLIENT_SECRET"]["valueFrom"]["secretKeyRef"] == {
        "name": "data-governance-datahub-auth-secrets",
        "key": "system_client_secret",
    }
    assert "DATAHUB_GMS_TOKEN" not in env
    assert container["volumeMounts"][0]["mountPath"] == "/opt/fast2dev"
    assert pod["volumes"][0]["configMap"]["name"] == "data-governance-datahub-mcp-fast2dev"

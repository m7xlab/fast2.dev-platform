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


def _tools(existing: set[str], calls: list, monkeypatch):
    import sys
    import types

    def execute_graphql(graph, query, variables, operation_name=None):
        calls.append((operation_name, query, variables))
        if operation_name == "exists":
            if "entityExists" in query:
                return {"entityExists": variables["urn"] in existing}
            return {"entity": {"urn": variables["urn"]}}
        field = query.split("{ ")[1].split("(")[0].strip()
        return {field: "urn:li:new"}

    graph = types.SimpleNamespace(emit=lambda mcp: calls.append(("emit", mcp.entityUrn, mcp.aspect)))
    helpers = types.SimpleNamespace(
        execute_graphql=execute_graphql,
        get_datahub_client=lambda: types.SimpleNamespace(_graph=graph),
    )

    class Aspect:
        def __init__(self, description):
            self.description = description

    schema = types.SimpleNamespace(**{n: type(n, (Aspect,), {}) for n in (
        "EditableChartPropertiesClass", "EditableDashboardPropertiesClass",
        "EditableDataFlowPropertiesClass", "EditableDataJobPropertiesClass")})
    stubs = {
        "mcp_server_datahub": types.SimpleNamespace(graphql_helpers=helpers),
        "mcp_server_datahub.__main__": types.SimpleNamespace(create_http_app=None),
        "mcp_server_datahub.mcp_server": types.SimpleNamespace(ToolType=None, _register_tool=None),
        "datahub.emitter.mcp": types.SimpleNamespace(
            MetadataChangeProposalWrapper=lambda entityUrn, aspect: types.SimpleNamespace(entityUrn=entityUrn, aspect=aspect)),
        "datahub.metadata.schema_classes": schema,
    }
    stubs["jwt"] = types.SimpleNamespace(PyJWKClient=lambda *a, **k: None)
    for name in ("httpx", "uvicorn", "starlette", "starlette.middleware", "starlette.middleware.base",
                 "starlette.requests", "starlette.responses", "datahub", "datahub.emitter", "datahub.metadata"):
        stubs.setdefault(name, types.ModuleType(name))
    script = _named("ConfigMap", "data-governance-datahub-mcp-fast2dev")["data"]["fast2dev_datahub_mcp.py"]
    for key, value in {"FAST2DEV_KEYCLOAK_ISSUER": "https://login.acme.example.com/realms/acme",
                       "FAST2DEV_MCP_AUDIENCE": "aud", "DATAHUB_GMS_URL": "http://gms",
                       "DATAHUB_SYSTEM_CLIENT_SECRET": "x"}.items():
        monkeypatch.setenv(key, value)
    for name, module in stubs.items():
        monkeypatch.setitem(sys.modules, name, module)
    namespace = {"__name__": "fast2dev_datahub_mcp"}
    exec(compile(script, "fast2dev_datahub_mcp.py", "exec"), namespace)
    return namespace


def test_create_tag_creates_a_tag_that_does_not_exist_yet(monkeypatch):
    calls = []
    tools = _tools(existing=set(), calls=calls, monkeypatch=monkeypatch)
    result = tools["create_tag"]("PII")
    assert result["created"] is True
    assert [c[0] for c in calls] == ["exists", "create"]
    assert calls[1][2] == {"input": {"id": "PII", "name": "PII"}}


def test_create_tools_keep_an_entity_that_already_exists(monkeypatch):
    calls = []
    tools = _tools(existing={"urn:li:domain:mobility", "urn:li:glossaryTerm:Revenue"}, calls=calls, monkeypatch=monkeypatch)
    assert tools["create_domain"]("mobility") == {"success": True, "urn": "urn:li:domain:mobility", "created": False}
    assert tools["create_glossary_term"]("Revenue")["created"] is False
    assert tools["create_glossary_node"]("Finance")["created"] is True
    assert [c[0] for c in calls] == ["exists", "exists", "exists", "create"]


def test_set_description_covers_dashboards_and_charts(monkeypatch):
    urn = "urn:li:dashboard:(superset,3)"
    calls = []
    tools = _tools(existing={urn}, calls=calls, monkeypatch=monkeypatch)
    assert tools["set_description"](urn, "Weekly sales") == {"success": True, "urn": urn}
    emitted = calls[-1]
    assert emitted[0] == "emit" and emitted[1] == urn
    assert type(emitted[2]).__name__ == "EditableDashboardPropertiesClass"
    assert emitted[2].description == "Weekly sales"


def test_set_description_refuses_a_missing_entity(monkeypatch):
    import pytest

    tools = _tools(existing=set(), calls=[], monkeypatch=monkeypatch)
    with pytest.raises(ValueError, match="does not exist"):
        tools["set_description"]("urn:li:chart:(superset,99)", "x")

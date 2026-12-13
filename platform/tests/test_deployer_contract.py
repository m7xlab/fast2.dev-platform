"""Contract between the CLI and the service deployers.

Every kwarg the CLI builds for a service must be accepted by that
deployer's ``__init__``, and every ``from_cli_args`` must only pass
arguments its own ``__init__`` and argparse block know about.
"""
import ast
import importlib.util
import inspect
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from cli.main import DeploymentManager

PLATFORM_DIR = Path(__file__).resolve().parents[1]
DEPLOYERS = PLATFORM_DIR / "deployers" / "services"

INFRA_SERVICES = {
    "1.0_secret_operator": "SecretManager",
    "2.0_cert_manager": "CertManager",
    "3.0_external_dns": "ExternalDNS",
    "4.0_traefik_lb": "TraefikIngress",
    "5.0_stackgres_postgresql": "StackgresPostgresqlDeployer",
    "6.0_services_metrics": "PlatformServicesMetrics",
    "7.0_services_monitoring": "PlatformMonitoring",
    "8.0_cluster_cleaner": "Platformk8sCleaner",
    "9.0_idp_sso_manager": "IdpSsoManager",
    "10.0_cluster_pvc_autoscaller": "Platformk8sPvcAutoscaler",
}
DATA_SERVICES = {
    "1.0_cicd_workload_runner": "Platformk8sGitRunner",
    "2.0_object_storage_operator": "PlatformObjectStorage",
    "2.5_services_logs": "PlatformServicesLogs",
    "3.0_data_cicd_workflows": "PlatformDataCicdWorkflows",
    "4.0_data_replication": "PlatformDataReplication",
    "4.5_data_streaming": "PlatformDataStreaming",
    "5.0_data_orchestration": "PlatformDataOrchestration",
    "6.0_data_modeling": "PlatformDataModeling",
    "7.0_data_governance": "DataGovernanceDeployer",
    "8.0_data_analysis": "DataAnalysisDeployer",
    "12.0_control_plane": "ControlPlaneDeployer",
    "13.0_data_mcp_hub": "PlatformMcpHub",
}
# Kwargs the CLI passes that a deployer deliberately swallows in **kwargs.
SWALLOWED = {
    "12.0_control_plane": {"app_version", "metadata_collector", "platform_environment"},
}
ALL_DEPLOYERS = (
    [("infra_services", name, cls) for name, cls in INFRA_SERVICES.items()]
    + [("data_services", name, cls) for name, cls in DATA_SERVICES.items()]
)

with open(PLATFORM_DIR / "cli/config/infrastructure_services_config.json") as f:
    INFRA_CONFIG = json.load(f)["infrastructure_services"]
with open(PLATFORM_DIR / "cli/config/data_services_config.json") as f:
    DATA_CONFIG = json.load(f)["data_services"]


def _load(group: str, service_file: str):
    spec = importlib.util.spec_from_file_location(
        f"contract_{group}_{service_file}", DEPLOYERS / group / f"{service_file}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def manager(tmp_path):
    state = SimpleNamespace(
        config={
            "customer": "acme",
            "domain_name": "example.com",
            "user_email": "ops@example.com",
            "cloud_provider": "gcp",
            "gcp_project_id": "acme-project",
            "project_region": "europe-west1",
            "platform_environment": "development",
            "streaming_enabled": True,
            "secrets_cert_provider": "selfsigned",
        },
        kubeconfig_path=str(tmp_path / "kubeconfig.yaml"),
        is_service_deployed=lambda group, service: False,
    )
    return DeploymentManager(state, dry_run=True)


def _assert_accepted(cls, service_file: str, params: dict):
    assert "method" not in params
    signature = inspect.signature(cls)
    signature.bind(**params)
    named = {
        name for name, parameter in signature.parameters.items()
        if parameter.kind is not parameter.VAR_KEYWORD
    }
    assert set(params) - named == SWALLOWED.get(service_file, set())


@pytest.mark.parametrize("service_file", list(INFRA_SERVICES))
def test_cli_kwargs_are_accepted_by_infra_deployer(manager, service_file):
    params = manager._prepare_service_parameters(service_file, INFRA_CONFIG[service_file], {})
    params.setdefault("customer", manager.state.config["customer"])
    cls = getattr(_load("infra_services", service_file), INFRA_SERVICES[service_file])
    _assert_accepted(cls, service_file, params)


@pytest.mark.parametrize("service_file", list(DATA_SERVICES))
def test_cli_kwargs_are_accepted_by_data_deployer(manager, service_file):
    params = manager._prepare_data_service_parameters(service_file, DATA_CONFIG[service_file], {})
    cls = getattr(_load("data_services", service_file), DATA_SERVICES[service_file])
    _assert_accepted(cls, service_file, params)


@pytest.fixture()
def offline(monkeypatch, tmp_path):
    def refuse(*args, **kwargs):
        raise AssertionError(f"deployer constructor ran a command: {args}")

    for name in ("run", "Popen", "check_output", "check_call", "call"):
        monkeypatch.setattr(subprocess, name, refuse)
    monkeypatch.setenv("FAST2DEV_SECRETS_DIR", str(tmp_path))
    (tmp_path / "acme_customer_vault_structure.json").write_text("{}")
    monkeypatch.chdir(PLATFORM_DIR)


@pytest.mark.parametrize("group,service_file,class_name", ALL_DEPLOYERS)
def test_deployer_is_constructed_from_cli_kwargs(manager, offline, group, service_file, class_name):
    if group == "infra_services":
        params = manager._prepare_service_parameters(service_file, INFRA_CONFIG[service_file], {})
        params.setdefault("customer", manager.state.config["customer"])
    else:
        params = manager._prepare_data_service_parameters(service_file, DATA_CONFIG[service_file], {})
    deployer = getattr(_load(group, service_file), class_name)(**params)
    assert deployer.customer == "acme"
    assert not hasattr(deployer, "method")


@pytest.mark.parametrize("group,service_file,class_name", ALL_DEPLOYERS)
def test_deployer_requires_the_generated_secret_file(manager, offline, tmp_path, group, service_file, class_name):
    if service_file in ("4.0_traefik_lb", "12.0_control_plane", "13.0_data_mcp_hub"):
        pytest.skip(f"{service_file} does not read the vault structure file")
    (tmp_path / "acme_customer_vault_structure.json").unlink()
    if group == "infra_services":
        params = manager._prepare_service_parameters(service_file, INFRA_CONFIG[service_file], {})
        params.setdefault("customer", manager.state.config["customer"])
    else:
        params = manager._prepare_data_service_parameters(service_file, DATA_CONFIG[service_file], {})
    cls = getattr(_load(group, service_file), class_name)
    if service_file == "1.0_secret_operator":
        with pytest.raises(FileNotFoundError, match="Secret file not found"):
            cls(**params).run()
    else:
        with pytest.raises(FileNotFoundError, match="Secret file not found"):
            cls(**params)


def _argparse_dests(tree: ast.Module) -> set:
    dests = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_argument"):
            continue
        explicit = [kw.value.value for kw in node.keywords if kw.arg == "dest"]
        if explicit:
            dests.add(explicit[0])
            continue
        flags = [arg.value for arg in node.args if isinstance(arg, ast.Constant)]
        long_flags = [flag for flag in flags if flag.startswith("--")] or flags
        dests.add(long_flags[0].lstrip("-").replace("-", "_"))
    return dests


@pytest.mark.parametrize("group,service_file,class_name", ALL_DEPLOYERS)
def test_from_cli_args_matches_init_and_argparse(group, service_file, class_name):
    path = DEPLOYERS / group / f"{service_file}.py"
    tree = ast.parse(path.read_text())
    class_node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    factory = next(
        (n for n in class_node.body if isinstance(n, ast.FunctionDef) and n.name == "from_cli_args"), None
    )
    if factory is None:
        pytest.skip(f"{service_file} has no from_cli_args")

    calls = [
        n for n in ast.walk(factory)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "cls"
    ]
    assert len(calls) == 1
    passed = {kw.arg for kw in calls[0].keywords}

    signature = inspect.signature(getattr(_load(group, service_file), class_name))
    accepts_extra = any(p.kind is p.VAR_KEYWORD for p in signature.parameters.values())
    named = {name for name, p in signature.parameters.items() if p.kind is not p.VAR_KEYWORD}
    required = {
        name for name, p in signature.parameters.items()
        if p.default is p.empty and p.kind is not p.VAR_KEYWORD
    }
    if not accepts_extra:
        assert passed <= named, f"from_cli_args passes unknown kwargs: {sorted(passed - named)}"
    assert required <= passed, f"from_cli_args omits required kwargs: {sorted(required - passed)}"

    read_from_args = {
        n.attr for n in ast.walk(factory)
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "args"
    }
    options = _argparse_dests(tree)
    if not options:
        return
    known = options | {"metadata_collector"}
    assert read_from_args <= known, f"from_cli_args reads undefined options: {sorted(read_from_args - known)}"


@pytest.mark.parametrize("module_name,class_name", [
    ("utils.customer_data_platform_repository_operator", "CustomerDataPlatformRepositoryOperator"),
    ("utils.infrastructure_deployment_operator", "InfrastructureDeploymentOperator"),
])
def test_cli_kwargs_are_accepted_by_phase_operators(module_name, class_name):
    tree = ast.parse((PLATFORM_DIR / "cli/main.py").read_text())
    calls = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == class_name
    ]
    assert len(calls) == 1
    passed = {kw.arg for kw in calls[0].keywords}
    signature = inspect.signature(getattr(importlib.import_module(module_name), class_name))
    required = {name for name, p in signature.parameters.items() if p.default is p.empty}
    assert passed <= set(signature.parameters)
    assert required <= passed


@pytest.mark.parametrize("platform,expected", [("superset", True), ("none", False), ("", True)])
def test_bi_choice_reaches_control_plane_argo_and_hub(manager, platform, expected):
    manager.state.config["secrets_data_analysis_platform"] = platform
    for service_file, key in (("12.0_control_plane", "analysis_enabled"),
                              ("3.0_data_cicd_workflows", "bi_enabled"),
                              ("13.0_data_mcp_hub", "bi_enabled")):
        params = manager._prepare_data_service_parameters(service_file, DATA_CONFIG[service_file], {})
        assert params[key] is expected, service_file


@pytest.mark.parametrize("platform,has_superset", [("superset", True), ("none", False)])
def test_control_plane_mcp_hub_list_follows_the_chart_default(manager, offline, tmp_path, platform, has_superset):
    import yaml

    manager.state.config["secrets_data_analysis_platform"] = platform
    params = manager._prepare_data_service_parameters("12.0_control_plane", DATA_CONFIG["12.0_control_plane"], {})
    deployer = getattr(_load("data_services", "12.0_control_plane"), DATA_SERVICES["12.0_control_plane"])(**params)
    deployer.chart_dir = tmp_path
    (tmp_path / "values.yaml").write_text(
        (PLATFORM_DIR / "charts/data_services_charts/data_control_plane/values.yaml").read_text())
    deployer._session_secret = lambda: "s"
    deployer._warehouse_stats_archive = lambda: ""
    values = yaml.safe_load(deployer._render_values().read_text())
    default = yaml.safe_load((tmp_path / "values.yaml").read_text())["mcpHub"]["services"].split(",")
    services = values["mcpHub"]["services"].split(",")
    assert ("superset" in services) is has_superset
    assert set(default) - set(services) == (set() if has_superset else {"superset"})
    assert values["analysis"]["enabled"] is has_superset


def test_bi_choice_mismatch_is_reported_once(manager, capsys):
    manager.state.config.update(data_bi_system="Superset ", secrets_data_analysis_platform="none")
    assert manager._bi_platform() == "superset"
    assert manager._bi_platform() == "superset"
    assert capsys.readouterr().out.count("Set both to the same value") == 1

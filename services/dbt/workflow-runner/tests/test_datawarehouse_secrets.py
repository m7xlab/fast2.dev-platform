"""DataWarehouseSecretsManager and warehouse type maps."""
from pathlib import Path
from unittest.mock import patch

import pytest

from fast2dev_dbt_runner.bash_operator.datawarehouse_secrets import DataWarehouseSecretsManager


@pytest.fixture
def manager(tmp_path, monkeypatch):
    DataWarehouseSecretsManager._instance = None
    m = DataWarehouseSecretsManager()
    m.secrets_base_path = str(tmp_path / "secrets")
    m.secrets_ready_file = tmp_path / "secrets_ready"
    real_mkdir = Path.mkdir

    def mkdir(self, *args, **kwargs):
        if str(self).startswith(str(tmp_path)):
            return real_mkdir(self, *args, **kwargs)
        return None

    monkeypatch.setattr(Path, "mkdir", mkdir)
    yield m
    DataWarehouseSecretsManager._instance = None


def _write_secrets(base, warehouse, values):
    d = Path(base) / warehouse
    d.mkdir(parents=True, exist_ok=True)
    for k, v in values.items():
        (d / k).write_text(v + "\n")


@pytest.mark.parametrize("value,expected", [
    ("1", "bigquery"), ("2", "snowflake"), ("3", "redshift"), ("4", "fabric"), ("6", "motherduck"),
    ("bigquery", "bigquery"), ("snowflake", "snowflake"), ("redshift", "redshift"),
    ("fabric", "fabric"), ("motherduck", "motherduck"), ("MotherDuck", "motherduck"),
])
def test_normalize_warehouse_type(manager, value, expected):
    assert manager._normalize_warehouse_type(value) == expected


def test_normalize_unknown_warehouse_type(manager):
    assert manager._normalize_warehouse_type("9") is None


def test_setup_motherduck_exports_token_and_database(manager):
    _write_secrets(manager.secrets_base_path, "motherduck",
                   {"MOTHERDUCK_TOKEN": "tok", "MOTHERDUCK_DATABASE": "analytics"})
    manager.setup_secrets("6")
    assert manager._current_warehouse_type == "motherduck"
    assert manager._warehouse_env_vars["motherduck"] == {
        "MOTHERDUCK_TOKEN": "tok", "MOTHERDUCK_DATABASE": "analytics"}
    assert manager.get_env_vars() == {"MOTHERDUCK_TOKEN": "tok", "MOTHERDUCK_DATABASE": "analytics"}
    assert manager.secrets_ready_file.exists()


def test_setup_motherduck_missing_secret_raises(manager):
    _write_secrets(manager.secrets_base_path, "motherduck", {"MOTHERDUCK_TOKEN": "tok"})
    with pytest.raises(ValueError, match="MOTHERDUCK_DATABASE"):
        manager.setup_secrets("motherduck")
    assert not manager.secrets_ready_file.exists()


def test_setup_redshift_unchanged(manager):
    values = {"REDSHIFT_PASSWORD": "p", "REDSHIFT_USER": "u",
              "REDSHIFT_HOST": "h", "REDSHIFT_PORT": "5439"}
    _write_secrets(manager.secrets_base_path, "redshift", values)
    manager.setup_secrets("3")
    assert manager.get_env_vars() == values


def test_dbt_hook_platform_map_has_motherduck():
    import ast
    from fast2dev_dbt_runner.bash_operator import dbt_hook
    tree = ast.parse(Path(dbt_hook.__file__).read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "DbtCliHook")
    assign = next(n for n in cls.body if isinstance(n, ast.Assign)
                  and any(getattr(t, "id", None) == "DWH_PLATFORM_MAP" for t in n.targets))
    platform_map = ast.literal_eval(assign.value)
    assert platform_map["6"] == "motherduck"
    assert set(platform_map.values()) == {"bigquery", "snowflake", "redshift", "fabric", "motherduck"}


@pytest.mark.parametrize("dwh", ["6", "motherduck", "MotherDuck"])
def test_k8s_operator_mounts_motherduck_secret(dwh):
    from fast2dev_dbt_runner import dbt_manifest_parser_k8s_operator as mod
    cls = mod.DbtManifestParser
    with patch.object(cls, "__init__", lambda self, **kwargs: None):
        p = cls.__new__(cls)
    p.airflow_vars = {"DATA_WAREHOUSE_PLATFORM": dwh}
    p.env_vars = []
    p.pod_name = "pod"
    p.namespace = "ns"
    p.image = "img"
    p.shared_task_guard = None
    with patch.object(mod, "k8s") as k8s, \
            patch.object(mod, "CustomKubernetesPodOperator") as op, \
            patch.object(mod, "guard_task_kwargs", return_value=("all_success", {})), \
            patch.object(p, "add_additional_env_variables", return_value=[]):
        p.create_dbt_kuberoperator_task("run", "all_success")
    k8s.V1SecretVolumeSource.assert_called_once_with(secret_name="data-warehouse-motherduck-secrets")
    assert op.called

"""Wizard: warehouse connection settings, config file keys and the backup notice."""
from types import SimpleNamespace

import pytest

import cli.main as cli_main
from cli.config import FINOPS_CONFIG_KEYS, WAREHOUSE_CONFIG_KEYS
from utils.customer_secret_manager_operations import CustomerSecretManager


def _manager(config=None):
    manager = cli_main.DeploymentManager.__new__(cli_main.DeploymentManager)
    manager.state = SimpleNamespace(config=dict(config or {}))
    return manager


def _answers(monkeypatch, values):
    asked = []

    def text(prompt, default="", validate=None):
        asked.append(prompt)
        return values.get(prompt, default)

    def hidden(prompt, default=""):
        asked.append(prompt)
        return values.get(prompt, default)

    monkeypatch.setattr(cli_main, "safe_input", text)
    monkeypatch.setattr(cli_main, "safe_input_long_credential", hidden)
    return asked


def test_bigquery_asks_no_warehouse_connection(monkeypatch):
    asked = _answers(monkeypatch, {})
    secrets = {"data_warehouse_platform": "bigquery"}
    _manager()._collect_warehouse_connection(secrets)
    assert asked == [] and secrets == {"data_warehouse_platform": "bigquery"}


def test_redshift_settings_are_collected_and_remembered(monkeypatch):
    _answers(monkeypatch, {
        "Enter Redshift host:": "rs.example.com",
        "Enter Redshift database:": "analytics",
        "Enter Redshift user:": "loader",
        "Enter Redshift password (input hidden):": "s3cret",
    })
    manager = _manager()
    secrets = {"data_warehouse_platform": "redshift"}
    manager._collect_warehouse_connection(secrets)
    assert secrets["redshift_host"] == "rs.example.com" and secrets["redshift_port"] == "5439"
    assert manager.state.config["secrets_redshift_database"] == "analytics"

    asked_again = _answers(monkeypatch, {})
    again = {"data_warehouse_platform": "redshift"}
    manager._collect_warehouse_connection(again)
    assert asked_again == [] and again["redshift_password"] == "s3cret"


def test_snowflake_password_is_optional(monkeypatch):
    _answers(monkeypatch, {
        "Enter Snowflake account identifier:": "acme-xy12345",
        "Enter Snowflake user:": "loader",
        "Enter Snowflake warehouse:": "COMPUTE_WH",
        "Enter Snowflake database:": "ANALYTICS",
    })
    manager = _manager()
    secrets = {"data_warehouse_platform": "snowflake"}
    manager._collect_warehouse_connection(secrets)
    assert secrets["snowflake_password"] == ""
    assert "secrets_snowflake_password" not in manager.state.config


def test_motherduck_settings_are_collected_and_token_is_hidden(monkeypatch):
    asked = _answers(monkeypatch, {
        "Enter MotherDuck database:": "analytics",
        "Enter MotherDuck token (input hidden):": "md-token",
    })
    hidden_prompts = []
    plain = cli_main.safe_input_long_credential
    monkeypatch.setattr(cli_main, "safe_input_long_credential",
                        lambda prompt, default="": hidden_prompts.append(prompt) or plain(prompt, default))
    manager = _manager()
    secrets = {"data_warehouse_platform": "motherduck"}
    manager._collect_warehouse_connection(secrets)
    assert secrets["motherduck_database"] == "analytics" and secrets["motherduck_token"] == "md-token"
    assert hidden_prompts == ["Enter MotherDuck token (input hidden):"]
    assert manager.state.config["secrets_motherduck_token"] == "md-token"
    assert manager.state.config["secrets_motherduck_database"] == "analytics"
    assert len(asked) == 2

    asked_again = _answers(monkeypatch, {})
    again = {"data_warehouse_platform": "motherduck"}
    manager._collect_warehouse_connection(again)
    assert asked_again == [] and again["motherduck_token"] == "md-token"


def test_motherduck_config_file_keys_map_to_state(tmp_path):
    from cli.config import load_config_from_file
    config = tmp_path / "deploy.yaml"
    config.write_text(
        "basic:\n  customer: acme\n"
        "secrets:\n  data_warehouse_platform: motherduck\n"
        "  motherduck_database: analytics\n  motherduck_token: md-token\n"
    )
    state = load_config_from_file(str(config))
    assert state["secrets_data_warehouse_platform"] == "motherduck"
    assert state["secrets_motherduck_database"] == "analytics"
    assert state["secrets_motherduck_token"] == "md-token"


def test_motherduck_values_fill_the_vault_placeholders():
    manager = CustomerSecretManager.__new__(CustomerSecretManager)
    manager.data_warehouse_platform = "motherduck"
    manager._initialize_optional_parameters({"motherduck_token": "md-token", "motherduck_database": "analytics"})
    assert manager.motherduck_token == "md-token" and manager.motherduck_database == "analytics"


def test_upgrade_does_not_ask_for_other_warehouses(monkeypatch):
    asked = _answers(monkeypatch, {})
    manager = _manager({"secrets_data_warehouse_platform": "bigquery"})
    manager.non_interactive = False
    answers = manager._collect_upgrade_answers(["motherduck_token", "motherduck_database", "redshift_user"])
    assert answers == {} and asked == []

    manager = _manager({"secrets_data_warehouse_platform": "motherduck"})
    manager.non_interactive = False
    _answers(monkeypatch, {"Enter MotherDuck token (input hidden):": "md-token"})
    answers = manager._collect_upgrade_answers(["motherduck_token", "redshift_user"])
    assert answers == {"motherduck_token": "md-token"}


def test_upgrade_without_a_known_warehouse_asks_for_every_key(monkeypatch):
    manager = _manager({})
    manager.non_interactive = False
    _answers(monkeypatch, {"Enter MotherDuck token (input hidden):": "md-token"})
    answers = manager._collect_upgrade_answers(["motherduck_token"])
    assert answers == {"motherduck_token": "md-token"}


@pytest.mark.parametrize("platform", ["snowflake", "redshift", "motherduck"])
def test_collected_fields_are_known_to_the_generator_and_the_config_file(platform):
    known = CustomerSecretManager.__new__(CustomerSecretManager)
    known.data_warehouse_platform = platform
    known._initialize_optional_parameters({})
    for key, *_ in cli_main.DeploymentManager.WAREHOUSE_CONNECTION_FIELDS[platform]:
        assert hasattr(known, key), key
        assert key in WAREHOUSE_CONFIG_KEYS, key


def test_finops_config_keys_match_the_wizard_state_keys():
    assert {f"finops_{key}" for key in FINOPS_CONFIG_KEYS} == set(cli_main.DeploymentManager.FINOPS_KEYS)


def test_backup_notice_names_what_is_not_backed_up(capsys):
    _manager()._display_backup_notice()
    out = capsys.readouterr().out
    for word in ("Backups are not configured", "fast2dev-global-psql", "vault-init", "RustFS"):
        assert word in out

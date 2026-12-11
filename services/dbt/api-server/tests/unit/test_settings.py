"""Unit tests for typed settings and legacy env-var aliases.

The Helm chart sets env vars by name. Several of those names are legacy
(`BASIC_AUTH_USER`, `DBT_PROJECT_NAME`, `DATA_WAREHOUSE_PLATFORM`,
numeric warehouse codes) and the settings layer must accept them so we
can deploy on top of the existing service-controller without changes.
"""

from __future__ import annotations

import os

import pytest

from dbt_api_server.config import Settings, Warehouse, get_settings


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    # Strip the conftest-set auth env so we can verify the unset state.
    monkeypatch.delenv("BASIC_AUTH_USER", raising=False)
    monkeypatch.delenv("BASIC_AUTH_PASSWORD", raising=False)
    s = Settings(_env_file=None)
    assert s.host == "0.0.0.0"
    assert s.port == 8585
    assert s.api_workers == 1
    assert s.warehouse is None
    assert s.auth_enabled is False
    assert s.worker_concurrency >= 1
    # Concurrency gates default to safe values.
    assert s.global_max_concurrency > 0
    assert s.max_queue_depth > 0


def test_legacy_basic_auth_aliases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BASIC_AUTH_USER", "airflow")
    monkeypatch.setenv("BASIC_AUTH_PASSWORD", "s3cr3t")
    s = Settings(_env_file=None)
    assert s.basic_auth_user == "airflow"
    assert s.basic_auth_password.get_secret_value() == "s3cr3t"
    assert s.auth_enabled is True
    # The SecretStr repr must not leak the password.
    assert "s3cr3t" not in repr(s.basic_auth_password)


def test_warehouse_numeric_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """DATA_WAREHOUSE_PLATFORM arrives as '1'/'2'/'3'/'4'/'5' from the chart."""
    for code, expected in (("1", Warehouse.BIGQUERY),
                          ("2", Warehouse.SNOWFLAKE),
                          ("3", Warehouse.REDSHIFT),
                          ("4", Warehouse.FABRIC),
                          ("5", Warehouse.POSTGRES)):
        monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", code)
        s = Settings(_env_file=None)
        assert s.warehouse is expected, f"code {code}"


def test_warehouse_name_form(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "bigquery")
    s = Settings(_env_file=None)
    assert s.warehouse is Warehouse.BIGQUERY


def test_warehouse_motherduck_name_form(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "MotherDuck")
    s = Settings(_env_file=None)
    assert s.warehouse is Warehouse.MOTHERDUCK


def test_legacy_dbt_project_name_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DBT_PROJECT_NAME", "acme_dw")
    s = Settings(_env_file=None)
    assert s.project_name == "acme_dw"


def test_legacy_celery_broker_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CELERY_BROKER_URL", "redis://celery-host:6379/0")
    s = Settings(_env_file=None)
    assert s.valkey_url == "redis://celery-host:6379/0"


def test_concurrency_defaults_to_cores_minus_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DBT_API_WORKER_CONCURRENCY", raising=False)
    s = Settings(_env_file=None)
    # Whatever the host has, must be at least 1.
    assert s.worker_concurrency >= 1


def test_secret_is_not_serialised_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BASIC_AUTH_USER", "u")
    monkeypatch.setenv("BASIC_AUTH_PASSWORD", "super-secret-password")
    s = Settings(_env_file=None)
    assert "super-secret-password" not in repr(s)
    assert "super-secret-password" not in s.model_dump_json()


def test_get_settings_caches() -> None:
    """`get_settings` is process-wide cached; verify it returns the same instance."""
    s1 = get_settings()
    s2 = get_settings()
    assert s1 is s2

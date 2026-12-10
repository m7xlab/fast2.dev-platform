import os

import pytest
import yaml


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for name in (
        "DATA_ANALYSIS_PLATFORM",
        "DATA_WAREHOUSE_PLATFORM",
        "GCP_SA_SECRET",
        "GCP_DATA_ANALYSIS_SA_SECRET",
        "TARGET",
        "GIT_BRANCH",
        "AIRFLOW_SECRET_FILE_NAME",
        "LIGHTDASH_URL",
        "LIGHTDASH_API_KEY",
        "SUPERSET_BASE_URL",
        "SUPERSET_USER",
        "SUPERSET_USER_PASSWORD",
        "METABASE_URL",
        "METABASE_API_KEY",
        "SNOWFLAKE_PRIVATE_KEY",
        "SNOWFLAKE_PASSPHRASE",
        "SNOWFLAKE_WAREHOUSE",
        "SNOWFLAKE_ROLE",
        "SNOWFLAKE_ACCOUNT",
        "SNOWFLAKE_USER",
        "GCP_PROJECT_NAME",
        "PROJECT_ID",
        "REDSHIFT_HOST",
        "MOTHERDUCK_TOKEN",
        "MOTHERDUCK_DATABASE",
    ):
        monkeypatch.delenv(name, raising=False)
    from fast2dev_bi import warehouse

    warehouse.reset()


def make_project(root, name="ivdrive", values=None, profiles=None, packages=None, dbt_name=None):
    path = root / name
    path.mkdir(parents=True)
    (path / "dbt_project.yml").write_text(yaml.safe_dump({"name": dbt_name or name, "version": "1.0.0"}))
    (path / "dbt_airflow_variables.yml").write_text(
        yaml.safe_dump({f"BASH_SECRETS_DBT_PRJ_{name.upper()}": values or {}})
    )
    (path / "profiles.yml").write_text(
        yaml.safe_dump(
            profiles
            or {
                name: {
                    "target": "dev",
                    "outputs": {
                        "dev": {"type": "bigquery", "project": "demo", "dataset": "analytics"},
                    },
                }
            }
        )
    )
    if packages is not None:
        (path / "packages.yml").write_text(yaml.safe_dump(packages))
    return path

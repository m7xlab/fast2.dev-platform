import os
import subprocess
from pathlib import Path

import pytest
import yaml


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("F2D_OUTPUT_DIR", str(tmp_path / "outputs"))
    monkeypatch.setenv("PRIVATE_ACCESS_NAME", "ci-bot")
    monkeypatch.setenv("PRIVATE_ACCESS_TOKEN", "s3cr3t")
    for name in ("GCP_SA_SECRET", "DATAHUB_GMS_URL", "DATAHUB_GMS_TOKEN", "DBT_E2E_TARGET", "AIRFLOW_SECRET_FILE_NAME"):
        monkeypatch.delenv(name, raising=False)


def make_project(root: Path, name: str, values: dict, dynamic: dict | None = None, root_key: str | None = None) -> Path:
    path = root / name
    path.mkdir(parents=True)
    (path / "dbt_project.yml").write_text(yaml.safe_dump({"name": name, "version": "1.0.0"}))
    key = root_key or f"BASH_SECRETS_DBT_PRJ_{name.upper()}"
    (path / "dbt_airflow_variables.yml").write_text(yaml.safe_dump({key: values}))
    if dynamic is not None:
        (path / "dynamic_dag_config.yml").write_text(yaml.safe_dump(dynamic))
    return path


@pytest.fixture
def git_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True,
                              env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}).stdout.strip()

    git("init", "-q", "-b", "main")
    return repo, git

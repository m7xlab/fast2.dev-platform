from pathlib import Path
from unittest import mock

import yaml

from fast2dev_ci.airflow import deploy as deploy_mod
from fast2dev_ci.airflow.deploy import _api_service_env
from fast2dev_ci.airflow.plan import Context, DagSpec
from fast2dev_ci.project import Project


def _spec() -> DagSpec:
    return DagSpec(
        name="single",
        key="API_SECRETS_DBT_PRJ_DEMO",
        dag_id="api_operator_demo",
        values={"DBT_PROJECT_NAME": "demo", "DBT_PROJECT_DIRECTORY": "demo"},
    )


def test_deploy_strips_quality_before_bash_pristine_copy(tmp_path, monkeypatch):
    """Bash operator publishes packages.yml without f2dq — must strip before copy."""
    project_dir = tmp_path / "carbid_faker_sales"
    project_dir.mkdir()
    (project_dir / "dbt_project.yml").write_text("name: carbid_faker_sales\n")
    (project_dir / "packages.yml").write_text(
        yaml.safe_dump(
            {
                "packages": [
                    {"git": "https://github.com/m7xlab/dbt-f2dq.git", "revision": "v1"},
                    {"package": "dbt-labs/dbt_utils", "version": "1.4.1"},
                ]
            }
        )
    )
    (project_dir / "dbt_airflow_variables.yml").write_text(
        yaml.safe_dump(
            {
                "BASH_SECRETS_DBT_PRJ_X": {
                    "OPERATOR": "bash",
                    "DAG_ID": "bash_operator_x",
                    "DBT_PROJECT_NAME": "carbid_faker_sales",
                    "MANIFEST_NAME": "m",
                    "DYNAMIC_DAG": "False",
                }
            }
        )
    )
    project = Project(project_dir)
    pristine_packages: list[dict] = []

    def fake_copytree(src, dst, **kwargs):
        Path(dst).mkdir(parents=True, exist_ok=True)
        pristine_packages.extend(yaml.safe_load((Path(src) / "packages.yml").read_text())["packages"])

    monkeypatch.setattr(deploy_mod.shutil, "copytree", fake_copytree)
    monkeypatch.setattr(deploy_mod.shutil, "rmtree", lambda *a, **k: None)
    monkeypatch.setattr(deploy_mod.warehouse, "prepare", lambda: None)
    monkeypatch.setattr(deploy_mod, "compile_manifest", lambda *a, **k: tmp_path / "manifest.json")
    (tmp_path / "manifest.json").write_text("{}")

    class FakeAirflow:
        def upsert_variable(self, key, value):
            pass

    monkeypatch.setattr(deploy_mod, "Airflow", FakeAirflow)

    class FakeRepo:
        def clone(self):
            return self

        def write(self, *a, **k):
            pass

        def push(self, *a, **k):
            pass

    monkeypatch.setattr(deploy_mod, "DagRepo", lambda workdir: FakeRepo())
    monkeypatch.setattr(deploy_mod.dags, "render", lambda *a, **k: "dag = None\n")

    spec = DagSpec(
        "single",
        "BASH_SECRETS_DBT_PRJ_X",
        "bash_operator_x",
        {"OPERATOR": "bash", "DAG_ID": "bash_operator_x", "DBT_PROJECT_NAME": "carbid_faker_sales", "MANIFEST_NAME": "m"},
    )
    deploy_mod.deploy(project, [spec], Context(env="e2e", branch="DD_261011_GKFIX", revision="0832430"), tmp_path / "work")
    assert pristine_packages == [{"package": "dbt-labs/dbt_utils", "version": "1.4.1"}]


def test_e2e_api_service_uses_small_requests_and_no_limits():
    env = _api_service_env(_spec(), Context(env="e2e", branch="feat/x", revision="abcdef1"))
    assert env["PHASE_ENVIRONMENT"] == "e2e"
    assert env["WORKER_NUM"] == "1"
    assert env["MAX_REQUESTS"] == "5"
    assert env["CPU_REQUEST"] == "300m"
    assert env["MEMORY_REQUEST"] == "512Mi"
    assert env["CPU_LIMIT"] == ""
    assert env["MEMORY_LIMIT"] == ""


def test_prod_api_service_keeps_main_merge_sizing():
    env = _api_service_env(_spec(), Context(env="prod", revision="abcdef1"))
    assert env["PHASE_ENVIRONMENT"] == "prod"
    assert env["WORKER_NUM"] == "10"
    assert env["MAX_REQUESTS"] == "45"
    assert env["CPU_REQUEST"] == "2000m"
    assert env["MEMORY_REQUEST"] == "4Gi"
    assert env["CPU_LIMIT"] == "2000m"
    assert env["MEMORY_LIMIT"] == "4Gi"


def test_teardown_waits_for_idle_before_deleting_secrets(tmp_path, monkeypatch):
    """BASH_SECRETS_* must survive until Airflow DAGs/TIs are idle."""
    project_dir = tmp_path / "demo"
    project_dir.mkdir()
    (project_dir / "dbt_project.yml").write_text("name: demo\n")
    project = Project(project_dir)
    order: list[str] = []

    class FakeAirflow:
        def pause(self, dag_id):
            order.append(f"pause:{dag_id}")

        def wait_until_idle(self, dag_id):
            order.append(f"idle:{dag_id}")

        def get_variable(self, key):
            return {}

        def delete_dag(self, dag_id):
            order.append(f"delete_dag:{dag_id}")

        def delete_variable(self, key):
            order.append(f"delete_var:{key}")

    class FakeRepo:
        def clone(self):
            order.append("repo_clone")
            return self

        def remove(self, *_a, **_k):
            pass

        def push(self, *_a, **_k):
            order.append("repo_push")

    monkeypatch.setattr(deploy_mod, "Airflow", FakeAirflow)
    monkeypatch.setattr(deploy_mod, "DagRepo", lambda workdir: FakeRepo())
    spec = DagSpec(
        "sale",
        "BASH_SECRETS_SALE",
        "bash_operator_sale_DD",
        {"OPERATOR": "bash", "DBT_PROJECT_NAME": "demo", "MANIFEST_NAME": "m"},
    )
    errors = deploy_mod.teardown(
        project, [spec], Context(env="e2e", branch="DD_x", revision="abc"), tmp_path / "work"
    )
    assert errors == []
    assert order == [
        "pause:bash_operator_sale_DD",
        "idle:bash_operator_sale_DD",
        "repo_clone",
        "repo_push",
        "delete_dag:bash_operator_sale_DD",
        "delete_var:BASH_SECRETS_SALE",
    ]

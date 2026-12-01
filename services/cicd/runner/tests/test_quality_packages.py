import yaml

from fast2dev_ci.project import DBT_QUALITY_EXCLUDE, Project, is_quality_package


def test_is_quality_package_hub_and_git():
    assert is_quality_package({"package": "f2dq"})
    assert is_quality_package({"git": "https://gitea.example/fast2dev/dbt-f2dq.git", "revision": "v1.0.0"})
    assert is_quality_package({"local": "../dbt-f2dq"})
    assert is_quality_package({"tarball": "https://github.com/m7xlab/dbt-f2dq/archive/refs/tags/v1.0.0.tar.gz", "name": "f2dq"})
    assert not is_quality_package({"package": "dbt-labs/dbt_utils", "version": "1.4.1"})
    assert not is_quality_package({"git": "https://github.com/dbt-labs/dbt-utils.git"})


def test_dbt_quality_exclude_is_f2dq():
    assert DBT_QUALITY_EXCLUDE == ("package:f2dq",)


def test_drop_quality_packages_strips_f2dq_git(tmp_path):
    project_dir = tmp_path / "demo"
    project_dir.mkdir()
    (project_dir / "dbt_project.yml").write_text(
        "name: demo\n"
        "macro-paths: [macros]\n"
        "models:\n"
        "  demo:\n"
        "    +materialized: view\n"
        "  f2dq:\n"
        "    internal:\n"
        "      +schema: f2dq\n"
        "vars:\n"
        "  f2dq:save_test_history: true\n"
        "  f2dq:store_table_samples: true\n"
    )
    (project_dir / "packages.yml").write_text(
        yaml.safe_dump(
            {
                "packages": [
                    {"git": "https://github.com/m7xlab/dbt-f2dq.git", "revision": "v1.0.0"},
                    {"package": "dbt-labs/dbt_utils", "version": "1.4.1"},
                ]
            }
        )
    )
    Project(project_dir).drop_quality_packages()
    kept = yaml.safe_load((project_dir / "packages.yml").read_text())["packages"]
    assert kept == [{"package": "dbt-labs/dbt_utils", "version": "1.4.1"}]
    project_yml = (project_dir / "dbt_project.yml").read_text()
    assert "macro-paths: [macros]" in project_yml
    assert "f2dq:save_test_history: false" in project_yml
    assert "f2dq:store_table_samples: false" in project_yml
    # models.f2dq block removed (var keys like f2dq:save_* remain, set false)
    assert "  f2dq:\n" not in project_yml
    assert "  demo:" in project_yml


def test_keep_quality_prod_follows_data_quality(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from fast2dev_ci.airflow.deploy import keep_quality

    monkeypatch.setenv("DATA_QUALITY_FORCE_E2E", "true")
    project, prod = Project(tmp_path), SimpleNamespace(e2e=False)
    assert keep_quality(project, prod, {"DATA_QUALITY": "True"})
    assert not keep_quality(project, prod, {"DATA_QUALITY": "False"})
    assert not keep_quality(project, prod, {})


def test_keep_quality_e2e_only_when_needed(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from fast2dev_ci.airflow.deploy import keep_quality

    monkeypatch.delenv("DATA_QUALITY_FORCE_E2E", raising=False)
    project, e2e = Project(tmp_path), SimpleNamespace(e2e=True)
    assert not keep_quality(project, e2e, {"DATA_QUALITY": "True"})
    assert keep_quality(project, e2e, {"DATA_QUALITY_FORCE_E2E": "True"})
    monkeypatch.setenv("DATA_QUALITY_FORCE_E2E", "true")
    assert keep_quality(project, e2e, {})

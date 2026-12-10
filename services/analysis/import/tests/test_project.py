from types import SimpleNamespace
import yaml

from conftest import make_project
from fast2dev_bi.project import Project, load


def test_drop_f2dq(tmp_path):
    path = make_project(
        tmp_path,
        packages={"packages": [{"tarball": "https://github.com/m7xlab/dbt-f2dq/archive/refs/tags/v1.1.0.tar.gz", "name": "f2dq"}, {"package": "dbt-labs/dbt_utils", "version": "1.0.0"}]},
    )
    project = Project(path)
    project.drop_quality_packages()
    data = yaml.safe_load((path / "packages.yml").read_text())
    assert [p["package"] for p in data["packages"]] == ["dbt-labs/dbt_utils"]


def test_create_vs_uuid(tmp_path):
    create = Project(make_project(tmp_path / "a", name="a", values={"DATA_ANALYSIS_PROJECT": "true"}))
    uuid = Project(make_project(tmp_path / "b", name="b", values={"DATA_ANALYSIS_PROJECT": "abc-123"}))
    off = Project(make_project(tmp_path / "c", name="c", values={"DATA_ANALYSIS_PROJECT": "false"}))
    assert create.analysis_enabled() and create.create_bi_project()
    assert uuid.analysis_enabled() and not uuid.create_bi_project()
    assert not off.analysis_enabled()


def test_load_rejects_non_dbt(tmp_path):
    try:
        load(tmp_path)
    except Exception as exc:
        assert "not a dbt project" in str(exc)
    else:
        raise AssertionError("expected error")


def test_target_from_profiles(tmp_path):
    path = make_project(tmp_path)
    assert Project(path).target() == "dev"


def test_snowflake_exports(tmp_path):
    path = make_project(
        tmp_path,
        profiles={
            "p": {
                "target": "prod",
                "outputs": {"prod": {"type": "snowflake", "database": "ANALYTICS", "warehouse": "WH", "role": "RL"}},
            }
        },
    )
    Project(path).export_snowflake_from_profile()
    import os

    assert os.environ["SNOWFLAKE_WAREHOUSE"] == "WH"
    assert os.environ["SNOWFLAKE_ROLE"] == "RL"


def test_motherduck_exports(tmp_path):
    path = make_project(
        tmp_path,
        profiles={
            "p": {
                "target": "prod",
                "outputs": {"prod": {"type": "duckdb", "path": "md:analytics", "schema": "marts"}},
            }
        },
    )
    Project(path).export_motherduck_from_profile()
    import os

    assert os.environ["MOTHERDUCK_DATABASE"] == "analytics"


def _write_artifacts(path, models, existing):
    import json

    target = path / "target"
    target.mkdir(exist_ok=True)
    nodes = {
        f"model.ivdrive.{m}": {
            "resource_type": "model", "package_name": "ivdrive", "name": m, "config": {"materialized": "table"},
        }
        for m in models
    }
    nodes["model.f2dq.f2dq_x"] = {"resource_type": "model", "package_name": "f2dq", "name": "f2dq_x", "config": {}}
    (target / "manifest.json").write_text(json.dumps({"nodes": nodes}))
    (target / "catalog.json").write_text(json.dumps({"nodes": {f"model.ivdrive.{m}": {} for m in existing}}))


def _recorder(project, monkeypatch, returncode=0):
    calls = []

    def fake_dbt(*a, **k):
        calls.append(a)
        return SimpleNamespace(returncode=returncode)

    monkeypatch.setattr(project, "docs_generate", lambda: None)
    monkeypatch.setattr(project, "dbt", fake_dbt)
    return calls


def test_run_empty_never_touches_existing_relations(tmp_path, monkeypatch):
    path = make_project(tmp_path)
    _write_artifacts(path, ["a", "b"], existing=["a", "b"])
    project = Project(path)
    calls = _recorder(project, monkeypatch)
    project.run_empty()
    assert calls == []


def test_run_empty_creates_only_missing_relations(tmp_path, monkeypatch):
    path = make_project(tmp_path)
    _write_artifacts(path, ["a", "b", "c"], existing=["a"])
    project = Project(path)
    calls = _recorder(project, monkeypatch)
    project.run_empty()
    assert len(calls) == 1
    args = calls[0]
    assert "--empty" in args
    selected = args[args.index("--select") + 1:args.index("--exclude")]
    assert list(selected) == ["b", "c"]


def test_run_empty_tolerates_failed_relations(tmp_path, monkeypatch):
    path = make_project(tmp_path)
    _write_artifacts(path, ["a", "b"], existing=["a"])
    project = Project(path)
    calls = _recorder(project, monkeypatch, returncode=1)
    project.run_empty()
    assert len(calls) == 1


def test_run_empty_without_catalog_does_nothing(tmp_path, monkeypatch):
    path = make_project(tmp_path)
    project = Project(path)
    calls = _recorder(project, monkeypatch)
    project.run_empty()
    assert calls == []

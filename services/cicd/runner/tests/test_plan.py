from datetime import datetime, timezone

import pytest

from conftest import make_project
from fast2dev_ci.airflow.dags import render
from fast2dev_ci.airflow.plan import Context, build
from fast2dev_ci.project import Project
from fast2dev_ci.tags import SINGLE
from fast2dev_ci.util import CIError

NOW = datetime(2026, 10, 1, 20, 15, tzinfo=timezone.utc)
URL = "https://github.com/acme/data-dbt-repository"
BASE = {
    "OPERATOR": "bash",
    "DAG_ID": "bash_operator_ivdrive",
    "MANIFEST_NAME": "ivdrive_manifest",
    "DBT_PROJECT_NAME": "ivdrive",
    "DYNAMIC_DAG": "False",
    "DATA_QUALITY": "True",
    "DATAHUB_ENABLED": "True",
    "DAG_TAG": ["dbt"],
}


def test_prod_single_dag(tmp_path):
    proj = Project(make_project(tmp_path, "ivdrive", BASE))
    [spec] = build(proj, Context(env="prod", revision="abc1234", repo_url=URL), now=NOW)
    assert spec.name == SINGLE
    assert spec.key == "BASH_SECRETS_DBT_PRJ_IVDRIVE"
    assert spec.dag_id == "bash_operator_ivdrive"
    assert spec.values["DATA_QUALITY"] == "True"
    assert spec.values["GITLINK_SECRET"] == "https://ci-bot:s3cr3t@github.com/acme/data-dbt-repository.git"


def test_e2e_single_dag_keeps_real_branch_and_slugs_names(tmp_path):
    proj = Project(make_project(tmp_path, "ivdrive", BASE))
    ctx = Context(env="e2e", branch="feature/new-model", revision="abc1234", repo_url=URL)
    [spec] = build(proj, ctx, now=NOW)
    assert spec.key == "BASH_SECRETS_DBT_PRJ_IVDRIVE_feature_new_model"
    assert spec.dag_id == "bash_operator_ivdrive__e2e__feature_new_model"
    v = spec.values
    assert v["GIT_BRANCH"] == "feature/new-model"
    assert v["BRANCH_SLUG"] == "feature_new_model"
    assert v["MANIFEST_NAME"] == "ivdrive_manifest_feature_new_model"
    assert v["TARGET"] == "test"
    assert v["DATA_QUALITY"] == v["DATAHUB_ENABLED"] == "False"
    assert v["E2E_MODE_EMPTY"] == "True"
    assert v["DBT_MODEL_SHARDING"] == v["DBT_MODEL"] == "True"
    assert v["EXTRA_E2E_POOL"] == v["SOURCE_E2E_TABLESAMPLE"] == "False"
    assert v["DAG_TAG"] == ["e2e", "review", "ivdrive", "feature_new_model"]
    assert v["DAG_SCHEDULE_INTERVAL"] == "15 2 * * *"


def test_secret_suffix_added_when_key_is_not_masked(tmp_path):
    proj = Project(make_project(tmp_path, "shop", {**BASE, "DAG_ID": "shop"}, root_key="DBT_PRJ_SHOP"))
    [spec] = build(proj, Context(env="prod", revision="a", repo_url=URL), now=NOW)
    assert spec.key == "DBT_PRJ_SHOP_SECRET"


def test_dynamic_dags_and_filter(tmp_path):
    values = {**BASE, "OPERATOR": "k8s", "DYNAMIC_DAG": "True", "DAG_ID": "k8s_operator_shop", "DBT_PROJECT_NAME": "shop"}
    dynamic = {"dags": {"daily": {"DBT_TAGS": ["daily"]}, "hourly": {"DBT_TAGS": ["hourly"], "DAG_ID": "shop_hourly"}}}
    proj = Project(make_project(tmp_path, "shop", values, dynamic=dynamic, root_key="K8S_SECRETS_DBT_PRJ_SHOP"))

    prod = build(proj, Context(env="prod", revision="a", repo_url=URL), now=NOW)
    assert [(s.key, s.dag_id) for s in prod] == [
        ("K8S_SECRETS_DBT_PRJ_SHOP_DAILY", "k8s_operator_shop_daily"),
        ("K8S_SECRETS_DBT_PRJ_SHOP_HOURLY", "shop_hourly"),
    ]

    [e2e] = build(proj, Context(env="e2e", branch="fix-1", revision="a", repo_url=URL), only=["hourly"], now=NOW)
    assert e2e.key == "K8S_SECRETS_DBT_PRJ_SHOP_HOURLY_fix_1"
    assert e2e.dag_id == "k8s_operator_shop_hourly__e2e__fix_1"
    assert e2e.values["MANIFEST_NAME"] == "shop_manifest_fix_1"
    assert e2e.values["GIT_BRANCH"] == "fix-1"


def test_dynamic_without_dags_fails(tmp_path):
    proj = Project(make_project(tmp_path, "shop", {**BASE, "DYNAMIC_DAG": "True"}, dynamic={"dags": {}}))
    with pytest.raises(CIError):
        build(proj, Context(env="prod", revision="a", repo_url=URL))


def test_waves():
    from fast2dev_ci.airflow.plan import DagSpec

    assert DagSpec("a", "k", "d", {"DBT_SEED": "True"}).wave == 1
    assert DagSpec("a", "k", "d", {"DBT_SNAPSHOT": "True"}).wave == 3
    assert DagSpec("a", "k", "d", {}).wave == 2


def test_render_replaces_key_and_version(tmp_path):
    proj = Project(make_project(tmp_path, "ivdrive", BASE))
    [spec] = build(proj, Context(env="e2e", branch="b", revision="abc1234", repo_url=URL), now=NOW)
    text = render(spec, "abc1234", job_id="wf-1")
    assert "AIRFLOW_VARS_SECRETS" not in text
    assert f'"{spec.key}"' in text
    assert 'app_version = "v.abc1234"' in text
    assert 'cd_cd_job_id = "wf-1"' in text
    assert "BRANCH_SLUG" in text
    compile(text, "dag.py", "exec")


def test_render_rejects_unknown_operator():
    from fast2dev_ci.airflow.plan import DagSpec

    with pytest.raises(CIError):
        render(DagSpec("a", "k", "d", {"OPERATOR": "docker"}), "v")


def test_e2e_levels_follow_depends_on():
    from fast2dev_ci.airflow.plan import DagSpec, e2e_levels

    a = DagSpec("a", "k", "d_a", {})
    b = DagSpec("b", "k", "d_b", {"DEPENDS_ON": "a"})
    c = DagSpec("c", "k", "d_c", {"E2E_DEPENDS_ON": ["b", "missing"]})
    snap = DagSpec("s", "k", "d_s", {"DBT_SNAPSHOT": "True"})
    levels, ignored = e2e_levels([c, snap, b, a])
    assert [[s.name for s in lvl] for lvl in levels] == [["a"], ["b"], ["c", "s"]] or \
        [[s.name for s in lvl] for lvl in levels] == [["a"], ["b"], ["c"], ["s"]]
    assert ignored == ["c -> missing"]


def test_e2e_levels_legacy_order_without_dependencies():
    from fast2dev_ci.airflow.plan import DagSpec, e2e_levels

    seed = DagSpec("seed", "k", "d1", {"DBT_SEED": "True"})
    model = DagSpec("model", "k", "d2", {})
    snap = DagSpec("snap", "k", "d3", {"DBT_SNAPSHOT": "True"})
    levels, _ = e2e_levels([snap, model, seed])
    assert [[s.name for s in lvl] for lvl in levels] == [["seed"], ["model"], ["snap"]]


def test_e2e_levels_cycle_fails():
    import pytest
    from fast2dev_ci.airflow.plan import DagSpec, e2e_levels
    from fast2dev_ci.util import CIError

    a = DagSpec("a", "k", "d_a", {"DEPENDS_ON": "b"})
    b = DagSpec("b", "k", "d_b", {"DEPENDS_ON": "a"})
    with pytest.raises(CIError):
        e2e_levels([a, b])


def test_e2e_flags_come_from_the_project(tmp_path):
    values = {**BASE, "E2E_MODE_EMPTY": "False", "DBT_MODEL_SHARDING": False, "EXTRA_E2E_POOL": "true",
              "SOURCE_E2E_TABLESAMPLE": "True"}
    proj = Project(make_project(tmp_path, "ivdrive", values))
    [spec] = build(proj, Context(env="e2e", branch="b", revision="abc1234", repo_url=URL), now=NOW)
    v = spec.values
    assert v["E2E_MODE_EMPTY"] == "False"
    assert v["DBT_MODEL_SHARDING"] == "False"
    assert v["EXTRA_E2E_POOL"] == "True"
    assert v["SOURCE_E2E_TABLESAMPLE"] == "True"


E2E_ONLY = ("E2E_MODE_EMPTY", "SOURCE_E2E_TABLESAMPLE", "DATA_QUALITY_FORCE_E2E", "EXTRA_E2E_POOL")


def test_production_dag_never_gets_e2e_keys(tmp_path):
    values = {**BASE, "E2E_MODE_EMPTY": "True", "SOURCE_E2E_TABLESAMPLE": "True",
              "DATA_QUALITY_FORCE_E2E": "True", "EXTRA_E2E_POOL": "True", "DBT_MODEL_SHARDING": "False"}
    proj = Project(make_project(tmp_path, "ivdrive", values))
    [spec] = build(proj, Context(env="prod", revision="abc1234", repo_url=URL), now=NOW)
    assert not set(E2E_ONLY) & set(spec.values)
    assert spec.values["DBT_MODEL_SHARDING"] == "False"


def test_dynamic_production_dags_never_get_e2e_keys(tmp_path):
    values = {**BASE, "OPERATOR": "k8s", "DYNAMIC_DAG": "True", "DAG_ID": "k8s_operator_shop",
              "DBT_PROJECT_NAME": "shop", "E2E_MODE_EMPTY": "True"}
    dyn = {"dags": {"hourly": {"DBT_TAGS": ["h"], "E2E_MODE_EMPTY": "True"}, "daily": {"DBT_TAGS": ["d"]}}}
    proj = Project(make_project(tmp_path, "shop", values, dynamic=dyn))
    specs = build(proj, Context(env="prod", revision="a", repo_url=URL), now=NOW)
    assert specs and all(not set(E2E_ONLY) & set(s.values) for s in specs)

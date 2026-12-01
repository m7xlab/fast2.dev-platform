from fast2dev_ci.tags import SINGLE, collect_tags, match_dags

MANIFEST = {
    "nodes": {
        "model.p.orders": {"resource_type": "model", "original_file_path": "models/orders.sql", "tags": ["sales"],
                           "depends_on": {"macros": ["macro.p.money"], "nodes": []}},
        "model.p.users": {"resource_type": "model", "original_file_path": "models/users.sql", "tags": ["crm"],
                          "depends_on": {"macros": [], "nodes": []}},
        "test.p.users_unique": {"resource_type": "test", "original_file_path": "tests/users_unique.sql", "tags": [],
                                "depends_on": {"macros": [], "nodes": ["model.p.users"]}},
    },
    "macros": {"macro.p.money": {"original_file_path": "macros/money.sql"}},
}
DYNAMIC = {"dags": {"sales": {"DBT_TAGS": ["sales"]}, "crm": {"DBT_TAGS": ["crm"]}}}


def test_collect_tags_from_models_macros_and_tests():
    assert collect_tags(MANIFEST, ["models/orders.sql"]) == {"sales"}
    assert collect_tags(MANIFEST, ["macros/money.sql"]) == {"sales"}
    assert collect_tags(MANIFEST, ["tests/users_unique.sql"]) == {"crm"}
    assert collect_tags(MANIFEST, ["README.md"]) == set()


def test_no_changes_skips():
    assert match_dags(dynamic=False, dynamic_config=None, changed_rel=[], manifest=None) == []


def test_single_dag_project():
    assert match_dags(dynamic=False, dynamic_config=None, changed_rel=["models/a.sql"], manifest=None) == [SINGLE]


def test_dynamic_matches_by_tag():
    assert match_dags(dynamic=True, dynamic_config=DYNAMIC, changed_rel=["models/users.sql"], manifest=MANIFEST) == ["crm"]


def test_dynamic_structural_change_selects_all():
    got = match_dags(dynamic=True, dynamic_config=DYNAMIC, changed_rel=["dbt_project.yml"], manifest=MANIFEST)
    assert got == ["sales", "crm"]


def test_nested_file_named_like_structural_is_not_structural():
    got = match_dags(dynamic=True, dynamic_config=DYNAMIC, changed_rel=["models/packages.yml"], manifest=MANIFEST)
    assert got == []

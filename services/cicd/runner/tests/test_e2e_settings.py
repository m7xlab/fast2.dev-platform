import re
from pathlib import Path

import pytest

from fast2dev_ci import e2e_settings
from fast2dev_ci.project import Project

F2DQ_MACROS = Path(__file__).resolve().parents[3] / "dbt-f2dq" / "macros"


def test_defaults_when_the_project_sets_nothing():
    assert e2e_settings.resolved({}) == {
        "E2E_MODE_EMPTY": "True",
        "DBT_MODEL_SHARDING": "True",
        "DBT_MODEL": "True",
        "EXTRA_E2E_POOL": "False",
        "SOURCE_E2E_TABLESAMPLE": "False",
    }


@pytest.mark.parametrize("raw", ["False", "false", False, "0", "no"])
def test_false_strings_are_false(raw):
    assert e2e_settings.flag({"E2E_MODE_EMPTY": raw}, "E2E_MODE_EMPTY") is False


@pytest.mark.parametrize(
    "values, expected",
    [
        ({}, False),
        ({"SOURCE_E2E_TABLESAMPLE": "True"}, False),
        ({"E2E_MODE_EMPTY": "False"}, False),
        ({"E2E_MODE_EMPTY": "False", "SOURCE_E2E_TABLESAMPLE": "True"}, True),
    ],
)
def test_samples_only_when_e2e_reads_data(values, expected):
    assert e2e_settings.use_tablesample(values) is expected


def _project(tmp_path, files):
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return Project(tmp_path)


def test_meta_keys_do_not_need_the_quality_package(tmp_path):
    project = _project(tmp_path, {
        "models/a.yml": "models:\n  - name: a\n    config:\n      meta:\n        f2dq_monitored: true\n        f2dq_time_filter: created_at\n",
        "models/a.sql": "select 1 as id\n",
    })
    assert not e2e_settings.project_uses_quality(project)


@pytest.mark.parametrize(
    "rel, text",
    [
        ("models/a.yml", "models:\n  - name: a\n    data_tests:\n      - f2dq.assert_true:\n          expression: id > 0\n"),
        ("models/a.yml", "models:\n  - name: a\n    tests:\n      - metric_in_range:\n          metric: row_count\n"),
        ("models/b.sql", "select * from {{ ref('f2dq_alerts') }}\n"),
        ("macros/m.sql", "{% macro m() %}{{ f2dq.metric('x') }}{% endmacro %}\n"),
    ],
)
def test_code_that_calls_f2dq_needs_the_package(tmp_path, rel, text):
    assert e2e_settings.project_uses_quality(_project(tmp_path, {rel: text}))


@pytest.mark.skipif(not F2DQ_MACROS.is_dir(), reason="dbt-f2dq sources not next to the runner")
def test_f2dq_test_list_matches_the_package():
    found = set()
    for path in F2DQ_MACROS.rglob("*.sql"):
        found.update(re.findall(r"\{%-?\s*test\s+(\w+)", path.read_text()))
    assert found == set(e2e_settings.F2DQ_TESTS)


def test_quality_decision_explains_why(tmp_path, monkeypatch):
    monkeypatch.delenv("DATA_QUALITY_FORCE_E2E", raising=False)
    project = _project(tmp_path, {"models/a.yml": "models:\n  - name: a\n    data_tests:\n      - f2dq.assert_true:\n          expression: id > 0\n"})
    assert e2e_settings.quality_decision(project, {}) == (True, "f2dq code is used in models/a.yml")
    assert e2e_settings.quality_decision(project, {"DATA_QUALITY_FORCE_E2E": "True"})[1].startswith("DATA_QUALITY_FORCE_E2E is 'True'")


def test_quality_decision_without_f2dq_code(tmp_path, monkeypatch):
    monkeypatch.delenv("DATA_QUALITY_FORCE_E2E", raising=False)
    kept, reason = e2e_settings.quality_decision(_project(tmp_path, {"models/a.sql": "select 1\n"}), {})
    assert not kept and reason.startswith("no model, test or macro calls f2dq code")


def test_describe_empty_run_says_samples_are_not_used():
    lines = e2e_settings.describe({"SOURCE_E2E_TABLESAMPLE": "True"})
    assert lines[0].startswith("empty run: on")
    assert "table samples: not used in an empty run" in lines
    assert "tasks: one per model" in lines and "pool: default pool" in lines


def test_describe_data_run_with_samples():
    lines = e2e_settings.describe({"E2E_MODE_EMPTY": "False", "SOURCE_E2E_TABLESAMPLE": "True", "DBT_MODEL_SHARDING": "False"})
    assert lines[:3] == ["empty run: off (models are built from real data)", "table samples: on (1% of each source)",
                         "tasks: all models in one batch"]

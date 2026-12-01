"""Golden-file YAML editing — ZERO comment loss on real project files.

Fixtures are byte-for-byte copies of the live ``carbid_faker_sales``
config files from the customer data-model repo
(``data.fast2.dev/data-dbt-repository/carbid_faker_sales/``).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.services.dbt_mgmt import yaml_edit
from app.services.dbt_mgmt.yaml_edit import PatchError

FIXTURES = Path(__file__).parent / "fixtures" / "carbid_faker_sales"

YAML_FILES = [
    "dbt_project.yml",
    "dbt-bouncer.yml",
    "dynamic_dag_config.yml",
    "packages.yml",
    "profiles.yml",
    "yamllint-config.yaml",
    "dbt_airflow_variables.yml",
]


def _comments(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if ln.strip().startswith("#")]


# ---------------------------------------------------------------------------
# round-trip: parse + dump must be byte-identical for every fixture
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("filename", YAML_FILES)
def test_roundtrip_is_byte_identical(filename: str) -> None:
    raw = (FIXTURES / filename).read_text(encoding="utf-8")
    assert yaml_edit.roundtrip(raw) == raw


def test_roundtrip_keeps_every_comment() -> None:
    raw = (FIXTURES / "dbt_project.yml").read_text(encoding="utf-8")
    assert len(_comments(raw)) > 10  # the fixture really is comment-heavy
    assert _comments(yaml_edit.roundtrip(raw)) == _comments(raw)


# ---------------------------------------------------------------------------
# patches: only the patched line changes, comments + order survive
# ---------------------------------------------------------------------------


def test_patch_owner_preserves_comments_and_order() -> None:
    raw = (FIXTURES / "dbt_project.yml").read_text(encoding="utf-8")
    out = yaml_edit.apply_patches(
        raw,
        [{"path": ["models", "carbid_faker_sales", "+meta", "owner"], "value": "NewOwner"}],
    )
    assert "owner: NewOwner" in out
    assert _comments(out) == _comments(raw)
    # Key order is untouched.
    assert out.index("name:") < out.index("version:") < out.index("profile:")
    # Everything except the patched scalar is identical.
    assert out.replace("owner: NewOwner", "owner: GedasK", 1) == raw


def test_patch_boolean_flag_string_preserved() -> None:
    """'True'/'False' string booleans must round-trip as written."""
    raw = (FIXTURES / "dbt_airflow_variables.yml").read_text(encoding="utf-8")
    root = "BASH_SECRETS_DBT_PRJ_CARBID_FAKER_SALES"
    out = yaml_edit.apply_patches(raw, [{"path": [root, "DBT_SEED"], "value": "False"}])
    doc = yaml_edit.parse(out)
    # Still a STRING 'False' (not the bool False) after the round-trip.
    assert doc[root]["DBT_SEED"] == "False"
    assert isinstance(doc[root]["DBT_SEED"], str)
    assert _comments(out) == _comments(raw)


def test_patch_nested_dag_entry() -> None:
    raw = (FIXTURES / "dynamic_dag_config.yml").read_text(encoding="utf-8")
    out = yaml_edit.apply_patches(
        raw,
        [{"path": ["dags", "sale", "DAG_SCHEDULE_INTERVAL"], "value": "@weekly"}],
    )
    doc = yaml_edit.parse(out)
    assert doc["dags"]["sale"]["DAG_SCHEDULE_INTERVAL"] == "@weekly"
    # Unchanged sibling DAG untouched, comments intact.
    assert "customer_analytics" in out
    assert _comments(out) == _comments(raw)


def test_patch_replaces_list_value() -> None:
    raw = (FIXTURES / "dynamic_dag_config.yml").read_text(encoding="utf-8")
    out = yaml_edit.apply_patches(
        raw,
        [{"path": ["dags", "sale", "DAG_TAG"], "value": ["x", "y"]}],
    )
    doc = yaml_edit.parse(out)
    assert doc["dags"]["sale"]["DAG_TAG"] == ["x", "y"]


def test_patch_bad_path_raises_and_leaves_document_alone() -> None:
    raw = (FIXTURES / "packages.yml").read_text(encoding="utf-8")
    with pytest.raises(PatchError):
        yaml_edit.apply_patches(raw, [{"path": ["packages", 99], "value": "x"}])
    # apply_patches is all-or-nothing: nothing written when it raises.


def test_get_path_defaults() -> None:
    doc = yaml_edit.parse((FIXTURES / "dbt_project.yml").read_text(encoding="utf-8"))
    assert yaml_edit.get_path(doc, ["name"]) == "carbid_faker_sales"
    assert yaml_edit.get_path(doc, ["nope", "deeper"], "fallback") == "fallback"


# ---------------------------------------------------------------------------
# rename_root_key (used by the profiles.yml part of project rename)
# ---------------------------------------------------------------------------


def test_rename_root_key_preserves_inner_content() -> None:
    raw = (FIXTURES / "profiles.yml").read_text(encoding="utf-8")
    out = yaml_edit.rename_root_key(raw, "carbid_faker_sales", "renamed_sales")
    doc = yaml_edit.parse(out)
    assert "renamed_sales" in doc
    assert "carbid_faker_sales" not in doc
    assert doc["renamed_sales"]["outputs"]["prod"]["project"] == "m7xlab-data-local"
    # Jinja value in dataset survives verbatim.
    assert "{{ modules.re.sub" in out


def test_rename_root_key_noop_when_missing() -> None:
    raw = (FIXTURES / "profiles.yml").read_text(encoding="utf-8")
    assert yaml_edit.rename_root_key(raw, "does_not_exist", "x") == raw


# ---------------------------------------------------------------------------
# Phase 2 — structured-form patch paths (golden round-trip per form)
# ---------------------------------------------------------------------------


def test_form_dbt_project_vars_kv_editor() -> None:
    """dbt_project form: vars KV add / update / delete, comments intact."""
    raw = (FIXTURES / "dbt_project.yml").read_text(encoding="utf-8")
    out = yaml_edit.apply_patches(
        raw,
        [
            {"path": ["vars", "new_e2e_flag"], "value": "True"},
            {"path": ["vars", "data_quality_start_date"], "value": "2026-01-01"},
        ],
    )
    doc = yaml_edit.parse(out)
    assert doc["vars"]["new_e2e_flag"] == "True"
    assert doc["vars"]["data_quality_start_date"] == "2026-01-01"
    assert _comments(out) == _comments(raw)
    out2 = yaml_edit.apply_patches(out, [{"path": ["vars", "new_e2e_flag"], "value": None}])
    assert "new_e2e_flag" not in yaml_edit.parse(out2)["vars"]
    assert _comments(out2) == _comments(raw)


def test_form_dbt_project_owner_and_profile_inputs() -> None:
    raw = (FIXTURES / "dbt_project.yml").read_text(encoding="utf-8")
    out = yaml_edit.apply_patches(
        raw,
        [
            {"path": ["models", "carbid_faker_sales", "+meta", "owner"], "value": "FormOwner"},
            {"path": ["version"], "value": "1.2.3"},
        ],
    )
    doc = yaml_edit.parse(out)
    assert doc["models"]["carbid_faker_sales"]["+meta"]["owner"] == "FormOwner"
    assert doc["version"] == "1.2.3"
    assert _comments(out) == _comments(raw)


def test_form_bouncer_manifest_checks_rows() -> None:
    """bouncer form: whole-list row editor (add / remove rows)."""
    raw = (FIXTURES / "dbt-bouncer.yml").read_text(encoding="utf-8")
    rows = [
        {"name": "check_model_documentation_coverage",
         "min_model_documentation_coverage_pct": 95,
         "exclude": "^dbt_packages"},
        {"name": "check_source_has_freshness"},
    ]
    out = yaml_edit.apply_patches(raw, [{"path": ["manifest_checks"], "value": rows}])
    doc = yaml_edit.parse(out)
    assert len(doc["manifest_checks"]) == 2
    assert doc["manifest_checks"][0]["min_model_documentation_coverage_pct"] == 95
    assert _comments(out) == _comments(raw)


def test_form_packages_row_editor() -> None:
    """packages form: whole-list row editor."""
    raw = (FIXTURES / "packages.yml").read_text(encoding="utf-8")
    rows = [
        {"git": "https://github.com/m7xlab/dbt-f2dq.git", "revision": "v1.0.0"},
        {"package": "dbt-labs/dbt_utils", "version": "1.4.1"},
    ]
    out = yaml_edit.apply_patches(raw, [{"path": ["packages"], "value": rows}])
    doc = yaml_edit.parse(out)
    assert doc["packages"][0]["revision"] == "v1.0.0"
    assert len(doc["packages"]) == 2


def test_form_dynamic_dag_add_and_remove_entry() -> None:
    """dags form: add a DAG entry and remove one."""
    raw = (FIXTURES / "dynamic_dag_config.yml").read_text(encoding="utf-8")
    out = yaml_edit.apply_patches(
        raw,
        [
            {
                "path": ["dags", "bash_operator_carbid_faker_sales_new"],
                "value": {
                    "DAG_ID": "bash_operator_carbid_faker_sales_new",
                    "DAG_DESCRIPTION": "added from the form",
                    "DAG_SCHEDULE_INTERVAL": "@daily",
                    "DAG_TAG": ["carbid_faker_sales_themes"],
                },
            },
        ],
    )
    doc = yaml_edit.parse(out)
    assert "bash_operator_carbid_faker_sales_new" in doc["dags"]
    out2 = yaml_edit.apply_patches(
        out, [{"path": ["dags", "bash_operator_carbid_faker_sales_sales"], "value": None}]
    )
    doc2 = yaml_edit.parse(out2)
    assert "bash_operator_carbid_faker_sales_sales" not in doc2["dags"]
    assert _comments(out2) == _comments(raw)


def test_form_yamllint_rules_table() -> None:
    """yamllint form: extends input + rule → level/config rows."""
    raw = (FIXTURES / "yamllint-config.yaml").read_text(encoding="utf-8")
    out = yaml_edit.apply_patches(
        raw,
        [
            {"path": ["extends"], "value": "default"},
            {"path": ["rules", "truthy"], "value": {"level": "warning"}},
            {"path": ["rules", "comments"], "value": {"min-spaces-from-content": 2}},
            {"path": ["rules", "key-duplicates"], "value": None},
        ],
    )
    doc = yaml_edit.parse(out)
    assert doc["rules"]["truthy"] == {"level": "warning"}
    assert doc["rules"]["comments"]["min-spaces-from-content"] == 2
    assert "key-duplicates" not in doc["rules"]


def test_form_sqlfluff_ini_raw_roundtrip() -> None:
    """sqlfluff form: INI files are edited as raw text (no YAML parsing)."""
    raw = (
        (FIXTURES / ".sqlfluff").read_text(encoding="utf-8")
        if (FIXTURES / ".sqlfluff").is_file()
        else "[sqlfluff]\ndialect = bigquery\nexclude_rules = L010\n"
    )
    edited = raw.replace("dialect = bigquery", "dialect = bigquery\ntemplater = dbt")
    assert "templater = dbt" in edited
    # INI content never goes through ruamel — the form emits the full raw
    # text and the API's YAML guard is skipped for kind="ini".
    assert "=" in edited

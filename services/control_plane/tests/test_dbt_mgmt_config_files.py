"""Config file registry — alias resolution + credential masking.

v1 secret policy: credential values are masked on read and rejected on
write; they must NEVER appear in an API response.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app.services.dbt_mgmt import config_files
from app.services.dbt_mgmt.config_files import MASK

FIXTURES = Path(__file__).parent / "fixtures" / "carbid_faker_sales"


@pytest.fixture()
def project_dir(tmp_path: Path) -> Path:
    dst = tmp_path / "carbid_faker_sales"
    shutil.copytree(FIXTURES, dst)
    return dst


# ---------------------------------------------------------------------------
# alias resolution — the old manager edited a nonexistent variables.yml
# ---------------------------------------------------------------------------


def test_airflow_variables_resolves_canonical_name(project_dir: Path) -> None:
    path = config_files.resolve(project_dir, "dbt_airflow_variables")
    assert path is not None and path.name == "dbt_airflow_variables.yml"


def test_airflow_variables_alias_k8s(tmp_path: Path) -> None:
    d = tmp_path / "proj"
    d.mkdir()
    (d / "k8s_dbt_airflow_variables.yml").write_text("X:\n  A: '1'\n")
    path = config_files.resolve(d, "dbt_airflow_variables")
    assert path is not None and path.name == "k8s_dbt_airflow_variables.yml"


def test_airflow_variables_alias_legacy_variables_yml(tmp_path: Path) -> None:
    d = tmp_path / "proj"
    d.mkdir()
    (d / "variables.yml").write_text("X:\n  A: '1'\n")
    path = config_files.resolve(d, "dbt_airflow_variables")
    assert path is not None and path.name == "variables.yml"


def test_canonical_name_wins_over_aliases(tmp_path: Path) -> None:
    d = tmp_path / "proj"
    d.mkdir()
    (d / "dbt_airflow_variables.yml").write_text("X:\n  A: '1'\n")
    (d / "variables.yml").write_text("Y:\n  A: '2'\n")
    path = config_files.resolve(d, "dbt_airflow_variables")
    assert path is not None and path.name == "dbt_airflow_variables.yml"


def test_all_eight_files_resolve(project_dir: Path) -> None:
    expected = {
        "dbt_project": "dbt_project.yml",
        "dbt_bouncer": "dbt-bouncer.yml",
        "dynamic_dag_config": "dynamic_dag_config.yml",
        "packages": "packages.yml",
        "profiles": "profiles.yml",
        "yamllint_config": "yamllint-config.yaml",
        "dbt_airflow_variables": "dbt_airflow_variables.yml",
        "sqlfluff": ".sqlfluff",
    }
    assert len(config_files.SPECS) == 8
    for file_id, filename in expected.items():
        path = config_files.resolve(project_dir, file_id)
        assert path is not None and path.name == filename


def test_unknown_file_id_raises(project_dir: Path) -> None:
    with pytest.raises(config_files.UnknownFileError):
        config_files.resolve(project_dir, "nope")


# ---------------------------------------------------------------------------
# secret detection semantics
# ---------------------------------------------------------------------------


def test_secret_paths_leaf_only() -> None:
    """``BASH_SECRETS_DBT_PRJ_*`` is a variable NAME, not a credential."""
    root = "BASH_SECRETS_DBT_PRJ_CARBID_FAKER_SALES"
    assert not config_files.path_is_secret([root, "DAG_OWNER"])
    assert config_files.path_is_secret(["prod", "outputs", "prod", "keyfile_json"])
    assert config_files.path_is_secret(["prod", "password"])
    assert not config_files.path_is_secret(["prod", "dataset"])


def test_secret_paths_finds_credentials_in_profiles(project_dir: Path) -> None:
    doc = config_files.read_file(project_dir, "profiles").parsed
    # The fixture uses oauth (no inline keyfile) — but a synthetic keyfile
    # must be detected at any depth.
    doc["carbid_faker_sales"]["outputs"]["prod"]["keyfile_json"] = '{"secret": "abc"}'
    paths = config_files.secret_paths(doc)
    assert any(p[-1] == "keyfile_json" for p in paths)


# ---------------------------------------------------------------------------
# masking — secret values never leave the API
# ---------------------------------------------------------------------------


def test_profiles_file_is_masked(project_dir: Path) -> None:
    # Add a credential to the fixture to prove masking.
    profiles = project_dir / "profiles.yml"
    raw = profiles.read_text(encoding="utf-8")
    profiles.write_text(
        raw.replace(
            "      method: oauth",
            "      method: service-account\n"
            "      keyfile_json: '{\"private_key\": \"SUPER-SECRET-VALUE\"}'",
        ),
        encoding="utf-8",
    )
    view = config_files.read_file(project_dir, "profiles")
    assert view.has_secrets and view.raw_is_masked
    assert "SUPER-SECRET-VALUE" not in view.raw
    assert MASK in view.raw
    assert view.secrets and view.secrets[0]["masked"] is True
    # parsed view is masked too
    assert "SUPER-SECRET-VALUE" not in str(view.parsed)
    # Phase 2: credential files are editable via the tri-state controls
    assert view.editable is True
    assert view.form == "profiles"


def test_mask_raw_block_scalar(project_dir: Path) -> None:
    raw = (
        "profile:\n"
        "  outputs:\n"
        "    prod:\n"
        "      keyfile_json: |\n"
        "        {\"a\": \"BLOCK-SECRET\"}\n"
        "      threads: 8\n"
    )
    masked, count = config_files.mask_raw(raw)
    assert "BLOCK-SECRET" not in masked
    assert count == 1
    assert "threads: 8" in masked  # unrelated line untouched


def test_mask_raw_keeps_comments() -> None:
    raw = "# top comment\npassword: hunter2  # trailing note\n"
    masked, count = config_files.mask_raw(raw)
    assert count == 1
    assert "# top comment" in masked
    assert "hunter2" not in masked


def test_non_secret_files_unmasked(project_dir: Path) -> None:
    view = config_files.read_file(project_dir, "dbt_airflow_variables")
    assert view.has_secrets is False
    assert "BASH_SECRETS_DBT_PRJ_CARBID_FAKER_SALES" in view.raw
    assert view.editable is True
    assert view.form == "params"


def test_form_mapping() -> None:
    # Phase 2: every config file has a structured form.
    assert config_files.FORM_FOR["dbt_airflow_variables"] == "params"
    assert config_files.FORM_FOR["dynamic_dag_config"] == "dags"
    assert config_files.FORM_FOR["dbt_project"] == "dbt_project"
    assert config_files.FORM_FOR["dbt_bouncer"] == "bouncer"
    assert config_files.FORM_FOR["packages"] == "packages"
    assert config_files.FORM_FOR["profiles"] == "profiles"
    assert config_files.FORM_FOR["yamllint_config"] == "yamllint"
    assert config_files.FORM_FOR["sqlfluff"] == "sqlfluff"
    assert set(config_files.FORM_FOR) == {s.file_id for s in config_files.SPECS}


def test_mask_diff_lines_never_leaks_secret_values() -> None:
    diff = [
        "--- a/profiles.yml",
        "+++ b/profiles.yml",
        "@@ -1,3 +1,3 @@",
        "   project: m7xlab-data-local",
        "-  password: OLD-SECRET",
        "+  password: NEW-SECRET",
        "-      keyfile_json: '{\"private_key\": \"SUPER-SECRET\"}'",
        "+      keyfile_json: '{\"private_key\": \"ROTATED\"}'",
    ]
    masked = config_files.mask_diff_lines(diff)
    text = "\n".join(masked)
    assert "OLD-SECRET" not in text
    assert "NEW-SECRET" not in text
    assert "SUPER-SECRET" not in text
    assert "ROTATED" not in text
    assert "+  password: ***MASKED***" in masked
    assert "-  password: ***MASKED***" in masked
    # Non-secret context is untouched.
    assert "   project: m7xlab-data-local" in masked

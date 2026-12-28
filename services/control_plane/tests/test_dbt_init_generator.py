"""Airbyte → staging generator and the Refresh-schema filter."""
from pathlib import Path

import yaml

from app.services.dbt_init import schema_from_airbyte as gen
from app.services.dbt_init.reinit_filter import prune_generated

STARGAZERS = {
    "stream": {
        "name": "stargazers",
        "jsonSchema": {
            "properties": {
                "user_id": {"type": ["null", "integer"]},
                "starred_at": {"type": ["null", "string"]},
                "user": {
                    "type": ["null", "object"],
                    "properties": {"id": {"type": ["null", "integer"]}, "login": {"type": ["null", "string"]}},
                },
            }
        },
    },
    "config": {"primaryKey": [["user_id"]]},
}


def test_flattened_columns_get_unique_names():
    _, model = gen.create_source_yml_dict(STARGAZERS, "stg_stargazers", "stargazers")
    names = [c["name"] for c in model["columns"]]
    assert len(names) == len(set(names))
    assert "user_id" in names and "user__id" in names
    tested = [c["name"] for c in model["columns"] if c.get("data_tests")]
    assert tested == ["user_id"]


def test_model_sql_is_lint_clean_and_unique(tmp_path):
    _, model = gen.create_source_yml_dict(STARGAZERS, "stg_stargazers", "stargazers")
    pairs = [(c["identifier"], c["name"]) for c in model["columns"]]
    gen._create_model(tmp_path, "bigquery", "raw_src", "stargazers", "stg_stargazers", pairs)
    sql = (tmp_path / "models" / "staging" / "raw_src" / "stg_stargazers.sql").read_text()
    assert "{{ source('raw_src', 'stargazers') }}" in sql
    assert "`user`.`id` as `user__id`" in sql
    assert sql.count("as `user_id`") == 1


def test_column_named_like_a_token_is_not_rewritten(tmp_path):
    gen._create_model(tmp_path, "bigquery", "raw", "t", "stg_t", [("source_name", "source_name")])
    sql = (tmp_path / "models" / "staging" / "raw" / "stg_t.sql").read_text()
    assert "`source_name` as `source_name`" in sql


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _generated(root: Path, tables: list[str]) -> Path:
    gen_dir = root / "gen"
    sources = {"version": 2, "sources": [{"name": "raw_src", "database": "db", "tables": [
        {"name": t, "identifier": t, "columns": []} for t in tables]}]}
    _write(gen_dir / "models" / "source.yml", yaml.dump(sources, sort_keys=False))
    for t in tables:
        _write(gen_dir / "models" / "staging" / "raw_src" / f"stg_{t}.sql", f"select 1 -- {t}\n")
        _write(gen_dir / "models" / "staging" / "raw_src" / f"stg_{t}.yml", "version: 2\n")
    return gen_dir


def _project(root: Path) -> Path:
    proj = root / "proj"
    _write(proj / "models" / "sources" / "_raw_src__sources.yml",
           "# curated sources\nversion: 2\nsources:\n  - name: raw_src\n    tables:\n      - name: commits\n")
    _write(proj / "models" / "staging" / "src" / "stg_src_issues.sql",
           "select * from {{ source('raw_src', 'issues') }}\n")
    return proj


def test_refresh_adds_nothing_when_every_stream_exists(tmp_path):
    gen_dir, proj = _generated(tmp_path, ["commits", "issues"]), _project(tmp_path)
    summary = prune_generated(gen_dir, proj)
    assert not summary.has_changes
    assert sorted(summary.skipped) == ["raw_src.commits", "raw_src.issues"]
    assert not list((gen_dir / "models").rglob("*.sql"))


def test_refresh_appends_new_table_to_existing_source_file(tmp_path):
    gen_dir, proj = _generated(tmp_path, ["commits", "stargazers"]), _project(tmp_path)
    summary = prune_generated(gen_dir, proj)
    assert summary.appended == {"models/sources/_raw_src__sources.yml": ["stargazers"]}
    text = (proj / "models" / "sources" / "_raw_src__sources.yml").read_text()
    assert text.startswith("# curated sources")
    assert "name: stargazers" in text
    assert not (gen_dir / "models" / "source.yml").exists()
    assert (gen_dir / "models" / "staging" / "raw_src" / "stg_stargazers.sql").exists()
    assert not (gen_dir / "models" / "staging" / "raw_src" / "stg_commits.sql").exists()


def test_refresh_new_source_goes_to_its_own_file(tmp_path):
    gen_dir = _generated(tmp_path, ["a"])
    proj = tmp_path / "proj"
    _write(proj / "models" / "x.sql", "select 1\n")
    summary = prune_generated(gen_dir, proj)
    assert summary.added == ["raw_src.a"]
    assert (gen_dir / "models" / "sources" / "_raw_src__sources.yml").exists()


def test_motherduck_model_sql_quotes_identifiers_and_reads_json(tmp_path):
    _, model = gen.create_source_yml_dict(STARGAZERS, "stg_stargazers", "stargazers")
    pairs = [(c["identifier"], c["name"]) for c in model["columns"]]
    gen._create_model(tmp_path, "motherduck", "raw_src", "stargazers", "stg_stargazers", pairs)
    sql = (tmp_path / "models" / "staging" / "raw_src" / "stg_stargazers.sql").read_text()
    assert '"user_id" as "user_id"' in sql
    assert "json_extract_string(\"user\", '$.id') as \"user__id\"" in sql
    assert "`" not in sql


def _render_motherduck(**extra) -> dict[str, str]:
    from app.services.dbt_init import renderer

    env = renderer._env()
    ctx = renderer._safe_context(
        {"dbt_project_name": "sales", "data_warehouse_platform": "motherduck", **extra}
    )
    return {
        "profiles.yml": env.get_template("dbt_profiles.yml.j2").render(**ctx),
        ".sqlfluff": env.get_template(".sqlfluff.j2").render(**ctx),
    }


def test_motherduck_profile_renders_three_duckdb_outputs():
    rendered = _render_motherduck(motherduck_database="analytics", motherduck_schema="prod")
    raw = rendered["profiles.yml"]
    assert "MOTHERDUCK_TOKEN" not in raw and "token" not in raw
    outputs = yaml.safe_load(raw)["sales"]["outputs"]
    assert set(outputs) == {"sa", "test", "dev"}
    for out in outputs.values():
        assert out["type"] == "duckdb"
        assert out["path"] == "md:analytics"
    assert outputs["sa"]["schema"] == "prod"
    assert "e2e_test_" in outputs["test"]["schema"]
    assert "dev_" in outputs["dev"]["schema"]
    assert "dialect = duckdb" in rendered[".sqlfluff"]


def test_motherduck_profile_schema_defaults_to_project_name():
    rendered = _render_motherduck(motherduck_database="analytics")
    assert yaml.safe_load(rendered["profiles.yml"])["sales"]["outputs"]["sa"]["schema"] == "sales"


def test_motherduck_secrets_fill_database_but_never_the_token():
    from app.services.dbt_init.secrets import merge_template_safe_secrets

    data: dict = {}
    merge_template_safe_secrets(
        data, {"motherduck_database": "analytics", "motherduck_token": "x"}, "motherduck"
    )
    assert data == {"motherduck_database": "analytics"}

    data = {"motherduck_database": "chosen"}
    merge_template_safe_secrets(data, {"motherduck_database": "analytics"}, "motherduck")
    assert data["motherduck_database"] == "chosen"


def test_motherduck_secrets_load_reads_database_file_only(tmp_path, monkeypatch):
    import asyncio

    from app.services.dbt_init.secrets import WarehouseSecrets

    base = tmp_path / "motherduck"
    base.mkdir()
    (base / "MOTHERDUCK_DATABASE").write_text("analytics\n")
    (base / "MOTHERDUCK_TOKEN").write_text("secret\n")
    monkeypatch.setenv("WAREHOUSE_SECRETS_DIR", str(tmp_path))
    monkeypatch.setattr(WarehouseSecrets, "_cache", {})
    assert asyncio.run(WarehouseSecrets.load("motherduck")) == {"motherduck_database": "analytics"}

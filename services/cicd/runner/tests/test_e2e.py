from pathlib import Path

from fast2dev_ci.e2e import _datasets_from_manifest, clean_data
from fast2dev_ci.project import PACKAGE_MACROS

MANIFEST = {
    "nodes": {
        "model.p.sale": {
            "resource_type": "model",
            "schema": "e2e_sale",
            "database": "proj",
            "tags": ["sale"],
        },
        "model.p.crm": {
            "resource_type": "model",
            "schema": "e2e_crm",
            "database": "proj",
            "tags": ["crm"],
        },
        "test.p.x": {
            "resource_type": "test",
            "schema": "ignored",
            "database": "proj",
            "tags": ["sale"],
        },
    }
}


def test_datasets_filter_by_tags():
    schemas, database = _datasets_from_manifest(MANIFEST, ["sale"])
    assert schemas == ["e2e_sale"]
    assert database == "proj"


def test_datasets_all_when_no_tags():
    schemas, database = _datasets_from_manifest(MANIFEST, [])
    assert schemas == ["e2e_crm", "e2e_sale"]
    assert database == "proj"


def test_delete_samples_drops_source_name_and_schema_suffixes():
    sql = (PACKAGE_MACROS / "create_tablesample_source.sql").read_text()
    delete = sql.split("{% macro delete_samples_for_dataset() %}", 1)[1]
    assert 'base_schema ~ "_" ~ source_name' in delete
    assert 'base_schema ~ "_" ~ source_dataset' in delete
    assert "delete_dataset(sample_database, sample_dataset)" in delete


def test_clean_data_drop_samples_is_fail_closed():
    src = Path(clean_data.__code__.co_filename).read_text()
    block = src.split("def clean_data", 1)[1].split("def default_timeout", 1)[0]
    assert "delete_samples_for_dataset" in block
    assert "cleanup_e2e_target_datasets" in block
    assert "check=False" not in block


def test_e2e_target_cleanup_drops_prefix_siblings():
    sql = (PACKAGE_MACROS / "cleanup_e2e_target_datasets.sql").read_text()
    assert "STARTS_WITH(schema_name, '{{ prefix }}_')" in sql
    assert "schema_name = '{{ prefix }}'" in sql
    assert "DROP SCHEMA IF EXISTS" in sql
    assert "raw_sys_" not in sql
    assert "carbid_faker" not in sql

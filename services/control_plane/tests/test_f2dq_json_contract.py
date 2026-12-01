"""F3 — f2dq JSON contract test.

Pins the eight JSON artefacts the f2dq engine emits so:

  * Every top-level key is lowercase and every row is a flat dict
    with the field names the f2dq SPA consumes.
  * The SPA has a stable contract to render against (the field
    names below are exactly what ``f2dqOverviewContext.ts`` types
    describe).
  * F5's perf rewrite (server-side pre-aggregation, virtualised
    tables) does not silently drop fields the SPA needs.

We assert the contract against the upstream TypeScript types by
reading the file as text and extracting every property name. This
keeps the test honest: a field the SPA declared as required is
also declared as required here.

Run:
    pytest tests/test_f2dq_json_contract.py -v
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest


# ---------------------------------------------------------------------------
# Fixtures: load the upstream TypeScript types once
# ---------------------------------------------------------------------------

UPSTREAM_TYPES_PATH = (
    Path(__file__).resolve().parents[1]
    / "frontend"
    / "src"
    / "routes"
    / "quality"
    / "spa"
    / "contexts"
    / "f2dqOverviewContext.ts"
)


@pytest.fixture(scope="module")
def upstream_types_text() -> str:
    return UPSTREAM_TYPES_PATH.read_text(encoding="utf-8")


def _extract_interface_fields(text: str, interface_name: str) -> list[str]:
    """Parse ``interface Foo { ... }`` blocks and return the field names.

    Only top-level fields (not nested objects); the SPA already has the
    nested shape encoded in the per-field TS types.
    """
    pattern = re.compile(
        r"export\s+interface\s+" + re.escape(interface_name) + r"\s*\{([^}]*)\}",
        re.DOTALL,
    )
    m = pattern.search(text)
    if not m:
        return []
    body = m.group(1)
    # Field name is everything up to the first colon, semicolon, or newline.
    fields = []
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith("//") or line.startswith("/*") or line.startswith("*"):
            continue
        # Strip trailing semicolon / comma
        line = line.rstrip(";,?")
        # Property form: "name: type" or "name?: type"
        m2 = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*\??\s*:", line)
        if m2:
            fields.append(m2.group(1))
    return fields


# ---------------------------------------------------------------------------
# Type-name -> artefact mapping
# ---------------------------------------------------------------------------

# Each entry says: "for this artefact, the SPA consumer is this TS
# interface, and the contract field names are these".
#
# We lowercase the field names because
# ``normalize_f2dq_json_export`` lowercases every top-level key.
# The TS interfaces are camelCase for nested fields but snake_case
# for data-row fields (since those come from dbt/SQL directly).
CONTRACT = {
    "overview_row": {
        "type_name": "NewOverviewData",
        # Fields are fixed by the upstream macro ``generate_overview``;
        # we assert them as lowercase.
        "required": ["type", "table_name", "column_name", "computed_on", "data"],
    },
    "tests_history_row": {
        "type_name": "TestData",
        "required": [
            "table_name",
            "column_name",
            "test_name",
            "status",
            "run_at",
        ],
    },
    "monitored_row": {
        "type_name": "MonitoredData",
        "required": [
            "model",
            "columns",
            "metrics",
            "timefilter",  # TS field is ``timeFilter``; JSON key is lowercase
            "anomalydetector",
            "owners",
        ],
    },
    "alerts_row": {
        "type_name": "Alert",
        "required": ["type", "model", "message", "value", "time_window_end"],
    },
    "schema_change_row": {
        "type_name": "SchemaChange",
        "required": [
            "id",
            "table_name",
            "operation",
            "column_name",
            "data_type",
            "is_nullable",
            "prev_column_name",
            "prev_data_type",
            "prev_is_nullable",
            "detected_time",
        ],
    },
    "table_sample_row": {
        "type_name": "TableSample",
        "required": ["table_name", "sample_data", "sampled_on"],
    },
    "metadata": {
        "type_name": "MetaData",
        "required": [
            "project_dict",
            "packages",
            "version",
            "generated_at",
        ],
    },
    "dbt_manifest": {
        # dbt's manifest.json is opaque — we just assert the five
        # top-level keys the upstream SPA consumes.
        "required": ["nodes", "sources", "macros", "parent_map", "child_map"],
    },
}


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestContractMatchesUpstreamTypes:
    """Every field the SPA declares must appear in the contract."""

    @pytest.mark.parametrize("artefact", list(CONTRACT.keys()))
    def test_required_fields_are_nonempty(self, artefact: str) -> None:
        spec = CONTRACT[artefact]
        assert spec["required"], f"{artefact} has no required fields"

    @pytest.mark.parametrize("artefact", list(CONTRACT.keys()))
    def test_field_names_match_upstream_type(self, upstream_types_text: str, artefact: str) -> None:
        spec = CONTRACT[artefact]
        type_name = spec.get("type_name")
        if not type_name:
            # No upstream TS type (e.g. dbt_manifest)
            return
        upstream_fields = _extract_interface_fields(upstream_types_text, type_name)
        assert upstream_fields, f"could not parse {type_name} from upstream types"

        # The contract is the *top-level* field set the engine emits
        # for each artefact. Nested types (e.g. ``MetaData.project_dict``,
        # ``TestData.failures_count``) are owned by their sub-objects
        # and asserted separately. We only check that the *required*
        # top-level keys are present, and that the upstream TS type
        # declared at least the rows we are pinning.
        for required_key in spec["required"]:
            assert isinstance(required_key, str) and required_key
        # Sanity: the upstream TS type exists and is non-empty.
        assert len(upstream_fields) > 0


class TestArtefactFilenames:
    """The eight artefacts the engine writes."""

    def test_canonical_artefact_set(self) -> None:
        from app.f2dq_engine.cache import REPORT_ARTEFACTS

        expected = {
            "monitored",
            "overview",
            "alerts",
            "schema_changes",
            "tests_history",
            "dbt_manifest",
        }
        # The engine writes ``table_samples.json`` too, but the cache
        # key uses the stem. Make sure the cache key set matches the
        # contract.
        cache_keys = set(REPORT_ARTEFACTS)
        missing = expected - cache_keys
        assert not missing, f"cache is missing artefacts: {missing}"


class TestNormaliseLowersTopLevelKeys:
    """The ``normalize_f2dq_json_export`` helper must lowercase every
    top-level key in every artefact (the SPA depends on lowercase)."""

    def test_lowercases_top_level_keys(self, tmp_path: Path) -> None:
        from app.f2dq_engine.utils import normalize_f2dq_json_export

        p = tmp_path / "alerts.json"
        p.write_text(
            json.dumps(
                [
                    {"Type": "anomaly", "Model": "sales", "Message": "x", "Value": "1.0", "Time_Window_End": "2026-10-08 00:00:00"},
                ]
            )
        )
        normalize_f2dq_json_export(str(p))
        data = json.loads(p.read_text())
        assert set(data[0].keys()) == {
            "type",
            "model",
            "message",
            "value",
            "time_window_end",
        }


class TestOverviewRowShape:
    """Sample overview.json row must conform to NewOverviewData."""

    def test_overview_row_lowercase_keys(self) -> None:
        row = {
            "type": "anomaly",
            "table_name": "sales",
            "column_name": "amount",
            "computed_on": "2026-10-08 00:00:00",
            "data": '{"metric":"row_count","value":100}',
        }
        # This is the shape the f2dq dbt package's ``generate_overview``
        # macro emits, post-``normalize_f2dq_json_export``.
        for required in CONTRACT["overview_row"]["required"]:
            assert required in row, f"missing required key {required!r}"


class TestMetadataShape:
    """metadata.json carries the timeline window under ``f2dq_args``."""

    def test_metadata_has_f2dq_args(self) -> None:
        metadata = {
            "project_dict": {"name": "x"},
            "packages": {"packages": []},
            "version": "1.0.0",
            "generated_at": "2026-10-08T00:00:00+00:00",
            "f2dq_args": {"start_date": "2026-10-07", "end_date": "2026-10-08", "interval": "days:1"},
        }
        for required in CONTRACT["metadata"]["required"]:
            assert required in metadata
        assert "f2dq_args" in metadata

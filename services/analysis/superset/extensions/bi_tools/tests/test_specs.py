import pytest

from fast2dev_bi_tools.specs import SpecError, build_native_filter, build_query_context, check_viz_type


def test_viz_type_names():
    assert check_viz_type(" world_map ") == "world_map"
    for bad in ("", "World Map", "x;drop", "1abc"):
        with pytest.raises(SpecError):
            check_viz_type(bad)


def test_world_map_query_context():
    form = {"viz_type": "world_map", "entity": "country_iso3", "metric": "count",
            "adhoc_filters": [
                {"expressionType": "SIMPLE", "subject": "market", "operator": "IN", "comparator": ["EU"], "clause": "WHERE"},
                {"expressionType": "SQL", "sqlExpression": "km > 0", "clause": "WHERE"},
                {"expressionType": "SIMPLE", "subject": "month", "operator": "TEMPORAL_RANGE", "comparator": "Last year", "clause": "WHERE"},
            ],
            "row_limit": 500}
    qc = build_query_context(7, form)
    q = qc["queries"][0]
    assert qc["datasource"] == {"id": 7, "type": "table"}
    assert q["columns"] == ["country_iso3"]
    assert q["metrics"] == ["count"]
    assert {"col": "market", "op": "IN", "val": ["EU"]} in q["filters"]
    assert {"col": "month", "op": "TEMPORAL_RANGE", "val": "Last year"} in q["filters"]
    assert q["extras"] == {"where": "(km > 0)"}
    assert q["row_limit"] == 500


def test_timeseries_axis_and_table_sort():
    qc = build_query_context(1, {"x_axis": "day", "time_grain_sqla": "P1M", "metrics": ["m"], "groupby": ["country"]})
    cols = qc["queries"][0]["columns"]
    assert cols[0]["columnType"] == "BASE_AXIS" and cols[0]["timeGrain"] == "P1M"
    assert cols[1] == "country"
    table = build_query_context(1, {"query_mode": "raw", "all_columns": ["a", "b"], "order_by_cols": ['["a", false]']})
    assert table["queries"][0]["columns"] == ["a", "b"]
    assert table["queries"][0]["orderby"] == [["a", False]]
    agg = build_query_context(1, {"groupby": ["g"], "metrics": ["m"], "timeseries_limit_metric": "m", "order_desc": True})
    assert agg["queries"][0]["orderby"] == [["m", False]]
    assert "all_columns" not in str(build_query_context(1, {"all_columns": ["x"]})["queries"][0]["columns"])


def test_pie_sort_by_metric_flag():
    metric = {"aggregate": "COUNT", "column": {"column_name": "v"}, "expressionType": "SIMPLE", "label": "Vehicles"}
    q = build_query_context(1, {"viz_type": "pie", "groupby": ["p"], "metric": metric, "sort_by_metric": True})["queries"][0]
    assert q["metrics"] == [metric]
    assert q["orderby"] == [[metric, False]]
    unsorted = build_query_context(1, {"viz_type": "pie", "groupby": ["p"], "metric": "m", "sort_by_metric": False})
    assert unsorted["queries"][0]["orderby"] == []


def test_select_filter_scope_and_default():
    f = build_native_filter({"name": "Market", "type": "select", "dataset_id": 3, "column": "market", "default": "EU"},
                            [1, 2, 3], [1, 3])
    assert f["filterType"] == "filter_select"
    assert f["targets"] == [{"datasetId": 3, "column": {"name": "market"}}]
    assert f["scope"]["excluded"] == [2] and f["chartsInScope"] == [1, 3]
    assert f["defaultDataMask"]["extraFormData"] == {"filters": [{"col": "market", "op": "IN", "val": ["EU"]}]}
    assert f["id"].startswith("NATIVE_FILTER-")


def test_time_filter_keeps_id():
    f = build_native_filter({"name": "Month", "type": "time", "default": "Last month"}, [1], [1], "NATIVE_FILTER-keep")
    assert f["id"] == "NATIVE_FILTER-keep"
    assert f["targets"] == [{}]
    assert f["defaultDataMask"]["extraFormData"] == {"time_range": "Last month"}


@pytest.mark.parametrize("spec, message", [
    ({"name": "x", "type": "dropdown"}, "filter type"),
    ({"type": "time"}, "name"),
    ({"name": "x", "type": "select", "dataset_id": 1}, "column"),
    ({"name": "x", "type": "select", "column": "c"}, "dataset_id"),
])
def test_invalid_filters(spec, message):
    with pytest.raises(SpecError, match=message):
        build_native_filter(spec, [], [])

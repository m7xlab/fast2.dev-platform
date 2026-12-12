"""Pure builders for chart query contexts and dashboard native filters."""

from __future__ import annotations

import json
import re
import secrets
import string
from typing import Any, Iterable

_VIZ_TYPE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_SINGLE_METRIC_KEYS = ("metric", "metric_2", "secondary_metric", "size", "x", "y")
_COLUMN_KEYS = ("groupby", "columns", "series", "entity", "all_columns", "groupbyColumns", "groupbyRows")
_FILTER_TYPES = {
    "select": "filter_select",
    "time": "filter_time",
    "range": "filter_range",
    "time_grain": "filter_timegrain",
    "time_column": "filter_timecolumn",
}
_NEEDS_COLUMN = {"select", "range"}
_NEEDS_DATASET = {"select", "range", "time_grain", "time_column"}
_ID_ALPHABET = string.ascii_letters + string.digits


class SpecError(ValueError):
    """A chart or filter spec is not valid."""


def check_viz_type(viz_type: str) -> str:
    viz_type = (viz_type or "").strip()
    if not _VIZ_TYPE.match(viz_type):
        raise SpecError(f"viz_type {viz_type!r} is not a Superset chart type name (for example world_map, echarts_timeseries_bar)")
    return viz_type


def _as_list(value: Any) -> list[Any]:
    if value is None or value == "":
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _metrics(form_data: dict[str, Any]) -> list[Any]:
    metrics = _as_list(form_data.get("metrics"))
    for key in _SINGLE_METRIC_KEYS:
        value = form_data.get(key)
        if isinstance(value, (dict, str)) and value and value not in metrics:
            if key in ("x", "y") and form_data.get("viz_type") != "bubble_v2":
                continue
            metrics.append(value)
    return metrics


def _columns(form_data: dict[str, Any]) -> list[Any]:
    columns: list[Any] = []
    x_axis = form_data.get("x_axis")
    if x_axis:
        if form_data.get("time_grain_sqla") and isinstance(x_axis, str):
            columns.append({
                "timeGrain": form_data["time_grain_sqla"],
                "columnType": "BASE_AXIS",
                "sqlExpression": x_axis,
                "label": x_axis,
                "expressionType": "SQL",
            })
        else:
            columns.append(x_axis)
    raw_mode = form_data.get("query_mode") == "raw"
    for key in _COLUMN_KEYS:
        if key == "all_columns" and not raw_mode:
            continue
        for column in _as_list(form_data.get(key)):
            if column not in columns:
                columns.append(column)
    return columns


def _filters(form_data: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    filters: list[dict[str, Any]] = []
    where: list[str] = []
    having: list[str] = []
    for adhoc in _as_list(form_data.get("adhoc_filters")):
        if not isinstance(adhoc, dict):
            continue
        if adhoc.get("expressionType") == "SQL" and adhoc.get("sqlExpression"):
            target = having if adhoc.get("clause") == "HAVING" else where
            target.append(f"({adhoc['sqlExpression']})")
        elif adhoc.get("expressionType") == "SIMPLE" and adhoc.get("subject"):
            clause: dict[str, Any] = {"col": adhoc["subject"], "op": adhoc.get("operator")}
            if "comparator" in adhoc:
                clause["val"] = adhoc["comparator"]
            filters.append(clause)
    extras: dict[str, str] = {}
    if where:
        extras["where"] = " AND ".join(where)
    if having:
        extras["having"] = " AND ".join(having)
    return filters, extras


def _orderby(form_data: dict[str, Any]) -> list[Any]:
    if form_data.get("orderby"):
        return list(form_data["orderby"])
    orderby: list[Any] = []
    for entry in _as_list(form_data.get("order_by_cols")):
        try:
            parsed = json.loads(entry) if isinstance(entry, str) else entry
        except ValueError:
            continue
        if isinstance(parsed, list) and len(parsed) == 2:
            orderby.append(parsed)
    if orderby:
        return orderby
    sort_metric = form_data.get("timeseries_limit_metric")
    if not sort_metric and form_data.get("sort_by_metric") is True:
        metrics = _metrics(form_data)
        sort_metric = metrics[0] if metrics else None
    if isinstance(sort_metric, (dict, str)) and sort_metric:
        orderby.append([sort_metric, not form_data.get("order_desc", True)])
    return orderby


def build_query_context(dataset_id: int, form_data: dict[str, Any], row_limit: int | None = None) -> dict[str, Any]:
    """A generic query context that reproduces the chart's base query.

    It holds the chart's columns, metrics, filters and sort so the saved chart
    can be queried by ``/api/v1/chart/{id}/data``, reports and alerts. Charts
    whose plugin post-processes data (pivots, rolling windows) return the
    underlying rows rather than the final shape.
    """
    filters, extras = _filters(form_data)
    query: dict[str, Any] = {
        "columns": _columns(form_data),
        "metrics": _metrics(form_data),
        "filters": filters,
        "extras": extras,
        "orderby": _orderby(form_data),
        "annotation_layers": [],
        "series_columns": [],
        "url_params": {},
        "custom_params": {},
        "custom_form_data": {},
    }
    if form_data.get("time_range"):
        query["time_range"] = form_data["time_range"]
    limit = row_limit or form_data.get("row_limit")
    if limit:
        query["row_limit"] = int(limit)
    return {
        "datasource": {"id": dataset_id, "type": "table"},
        "force": False,
        "queries": [query],
        "form_data": form_data,
        "result_format": "json",
        "result_type": "full",
    }


def new_filter_id() -> str:
    return "NATIVE_FILTER-" + "".join(secrets.choice(_ID_ALPHABET) for _ in range(10))


def _default_mask(kind: str, column: str | None, default: Any) -> dict[str, Any]:
    mask: dict[str, Any] = {"extraFormData": {}, "filterState": {}, "ownState": {}}
    if default is None:
        return mask
    if kind == "time":
        mask["extraFormData"] = {"time_range": str(default)}
        mask["filterState"] = {"value": str(default)}
    elif kind == "select":
        values = _as_list(default)
        mask["extraFormData"] = {"filters": [{"col": column, "op": "IN", "val": values}]}
        mask["filterState"] = {"value": values}
    elif kind == "range":
        low, high = (list(default) + [None, None])[:2]
        bounds = []
        if low is not None:
            bounds.append({"col": column, "op": ">=", "val": low})
        if high is not None:
            bounds.append({"col": column, "op": "<=", "val": high})
        mask["extraFormData"] = {"filters": bounds}
        mask["filterState"] = {"value": [low, high]}
    elif kind == "time_grain":
        mask["extraFormData"] = {"time_grain_sqla": str(default)}
        mask["filterState"] = {"value": [str(default)]}
    return mask


def build_native_filter(
    spec: dict[str, Any],
    dashboard_chart_ids: Iterable[int],
    in_scope: Iterable[int],
    existing_id: str | None = None,
) -> dict[str, Any]:
    """One entry of ``json_metadata.native_filter_configuration``."""
    kind = str(spec.get("type", "")).lower()
    if kind not in _FILTER_TYPES:
        raise SpecError(f"filter type must be one of {sorted(_FILTER_TYPES)}, got {kind!r}")
    name = str(spec.get("name") or "").strip()
    if not name:
        raise SpecError("every filter needs a name")
    column = spec.get("column")
    dataset_id = spec.get("dataset_id")
    if kind in _NEEDS_COLUMN and not column:
        raise SpecError(f"filter '{name}': a {kind} filter needs a column")
    if kind in _NEEDS_DATASET and not isinstance(dataset_id, int):
        raise SpecError(f"filter '{name}': a {kind} filter needs a dataset_id")
    target: dict[str, Any] = {}
    if isinstance(dataset_id, int):
        target["datasetId"] = dataset_id
    if column:
        target["column"] = {"name": column}
    scope = sorted(set(in_scope))
    excluded = sorted(set(dashboard_chart_ids) - set(scope))
    control: dict[str, Any] = {"enableEmptyFilter": bool(spec.get("required", False))}
    if kind == "select":
        control.update({
            "multiSelect": bool(spec.get("multi", True)),
            "searchAllOptions": bool(spec.get("search_all_options", False)),
            "inverseSelection": False,
            "defaultToFirstItem": False,
            "sortAscending": bool(spec.get("sort_ascending", True)),
        })
    return {
        "id": existing_id or new_filter_id(),
        "name": name,
        "type": "NATIVE_FILTER",
        "filterType": _FILTER_TYPES[kind],
        "targets": [target],
        "controlValues": control,
        "defaultDataMask": _default_mask(kind, column, spec.get("default")),
        "cascadeParentIds": [],
        "scope": {"rootPath": ["ROOT_ID"], "excluded": excluded},
        "chartsInScope": scope,
        "tabsInScope": [],
        "description": str(spec.get("description") or ""),
    }

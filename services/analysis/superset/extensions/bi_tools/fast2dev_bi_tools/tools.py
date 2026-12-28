"""fast2.dev BI tools for Superset's MCP service.

Every tool runs as the calling user: the MCP auth hook resolves the hub's
token to that user's Superset account, and the writes go through Superset's
own commands, which check ownership and permissions the same way the UI does.
"""

import json
import logging
from typing import Annotated, Any

from pydantic import Field
from superset_core.mcp.decorators import ToolAnnotations, tool

from fast2dev_bi_tools.layout import LayoutError, build_position, check_position
from fast2dev_bi_tools.specs import (
    SpecError,
    build_native_filter,
    build_query_context,
    check_viz_type,
)

logger = logging.getLogger(__name__)

_MAX_ROWS = 1000
_METRIC_FIELDS = ("id", "metric_name", "expression", "verbose_name", "description", "d3format", "metric_type", "warning_text")
_COLUMN_FIELDS = ("id", "column_name", "verbose_name", "description", "expression", "filterable", "groupby", "is_dttm", "python_date_format", "type")
_COLUMN_EDITABLE = {"verbose_name", "description", "expression", "filterable", "groupby", "is_dttm", "python_date_format"}


def _error(message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "error": message, **extra}


def _command_error(exc: Exception) -> dict[str, Any]:
    messages = getattr(exc, "normalized_messages", None)
    detail = messages() if callable(messages) else None
    return _error(str(exc) or type(exc).__name__, **({"details": detail} if detail else {}))


def _guarded(fn):  # type: ignore[no-untyped-def]
    """Turn Superset command and security errors into a readable result."""
    from functools import wraps

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        from superset.commands.exceptions import CommandException
        from superset.exceptions import SupersetException, SupersetSecurityException

        try:
            return fn(*args, **kwargs)
        except (LayoutError, SpecError) as exc:
            return _error(str(exc))
        except SupersetSecurityException as exc:
            return _error(f"Permission denied: {exc.error.message if getattr(exc, 'error', None) else exc}")
        except (CommandException, SupersetException) as exc:
            return _command_error(exc)

    return wrapper


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def _base_url() -> str:
    from superset.mcp_service.utils.url_utils import get_superset_base_url

    return get_superset_base_url().rstrip("/")


def _chart_or_error(chart_id: int) -> tuple[Any, dict[str, Any] | None]:
    from superset.daos.chart import ChartDAO

    chart = ChartDAO.find_by_id(chart_id)
    if chart is None:
        return None, _error(f"Chart {chart_id} not found or not visible to you")
    return chart, None


def _dashboard_or_error(dashboard_id: int) -> tuple[Any, dict[str, Any] | None]:
    from superset.daos.dashboard import DashboardDAO

    dashboard = DashboardDAO.find_by_id(dashboard_id)
    if dashboard is None:
        return None, _error(f"Dashboard {dashboard_id} not found or not visible to you")
    return dashboard, None


def _dataset_or_error(dataset_id: int) -> tuple[Any, dict[str, Any] | None]:
    from superset.daos.dataset import DatasetDAO

    dataset = DatasetDAO.find_by_id(dataset_id)
    if dataset is None:
        return None, _error(f"Dataset {dataset_id} not found or not visible to you")
    return dataset, None


# ---------------------------------------------------------------- charts


@tool(
    name="save_chart",
    tags=["mutate"],
    class_permission_name="Chart",
    annotations=ToolAnnotations(title="Create or update a chart (any chart type)", readOnlyHint=False, destructiveHint=False),
)
@_guarded
def save_chart(
    name: Annotated[str, Field(description="Chart title")],
    viz_type: Annotated[str, Field(description="Superset chart type, e.g. world_map, country_map, deck_scatter, treemap_v2, heatmap_v2, box_plot, histogram_v2, big_number_total, echarts_timeseries_bar, table")],
    params: Annotated[dict[str, Any], Field(description="Chart form data as Superset stores it (metrics, groupby, adhoc_filters, colours, ...). Read an existing chart with get_chart_params to see the shape for a chart type.")],
    dataset_id: Annotated[int | None, Field(description="Dataset id; required when creating")] = None,
    chart_id: Annotated[int | None, Field(description="Update this chart instead of creating a new one")] = None,
    merge_params: Annotated[bool, Field(description="On update, merge params into the saved ones instead of replacing them")] = False,
    query_context: Annotated[dict[str, Any] | None, Field(description="Optional explicit query context; built from params when omitted")] = None,
    dashboard_ids: Annotated[list[int] | None, Field(description="Dashboards to attach the chart to (you must own them)")] = None,
    description: Annotated[str | None, Field(description="Chart description")] = None,
) -> dict[str, Any]:
    """Create or update a saved chart of any Superset chart type, including maps.

    Always stores a query context, so the chart works with chart data queries,
    reports and alerts. To place the chart on a dashboard grid use
    set_dashboard_layout.
    """
    from superset.commands.chart.create import CreateChartCommand
    from superset.commands.chart.update import UpdateChartCommand

    viz_type = check_viz_type(viz_type)
    existing = None
    if chart_id is not None:
        existing, err = _chart_or_error(chart_id)
        if err:
            return err
        dataset_id = dataset_id or existing.datasource_id
        if merge_params:
            params = {**json.loads(existing.params or "{}"), **params}
    if dataset_id is None:
        return _error("dataset_id is required to create a chart")
    _, err = _dataset_or_error(dataset_id)
    if err:
        return err

    form_data = {**params, "viz_type": viz_type, "datasource": f"{dataset_id}__table"}
    if chart_id is not None:
        form_data["slice_id"] = chart_id
    context = query_context or build_query_context(dataset_id, form_data)
    payload: dict[str, Any] = {
        "slice_name": name,
        "viz_type": viz_type,
        "params": json.dumps(form_data),
        "query_context": json.dumps(context),
        "datasource_id": dataset_id,
        "datasource_type": "table",
    }
    if description is not None:
        payload["description"] = description
    if dashboard_ids is not None:
        payload["dashboards"] = dashboard_ids

    if existing is None:
        chart = CreateChartCommand(payload).run()
    else:
        chart = UpdateChartCommand(existing.id, payload).run()
    return {
        "ok": True,
        "chart_id": chart.id,
        "name": name,
        "viz_type": viz_type,
        "url": f"{_base_url()}/explore/?slice_id={chart.id}",
    }


@tool(
    name="get_chart_params",
    tags=["discovery"],
    class_permission_name="Chart",
    annotations=ToolAnnotations(title="Read a chart's saved params", readOnlyHint=True),
)
@_guarded
def get_chart_params(chart_id: Annotated[int, Field(description="Chart id")]) -> dict[str, Any]:
    """Return a chart's chart type, dataset, saved params and query context.

    Use it to copy the params shape of a chart made in the UI (for example a
    World Map) before calling save_chart.
    """
    chart, err = _chart_or_error(chart_id)
    if err:
        return err
    return {
        "ok": True,
        "chart_id": chart.id,
        "name": chart.slice_name,
        "viz_type": chart.viz_type,
        "dataset_id": chart.datasource_id,
        "params": json.loads(chart.params or "{}"),
        "query_context": json.loads(chart.query_context) if chart.query_context else None,
        "dashboard_ids": [d.id for d in chart.dashboards],
    }


@tool(
    name="query_chart",
    tags=["data"],
    class_permission_name="Chart",
    method_permission_name="read",
    annotations=ToolAnnotations(title="Query a saved chart's data", readOnlyHint=True),
)
@_guarded
def query_chart(
    chart_id: Annotated[int, Field(description="Chart id")],
    row_limit: Annotated[int, Field(description="Maximum rows to return", ge=1, le=_MAX_ROWS)] = 100,
    filters: Annotated[list[dict[str, Any]] | None, Field(description="Extra filters, e.g. [{\"col\": \"country\", \"op\": \"IN\", \"val\": [\"LTU\"]}]")] = None,
    time_range: Annotated[str | None, Field(description="Override the time range, e.g. 'Last month'")] = None,
) -> dict[str, Any]:
    """Run the same query the saved chart runs, with its saved filters.

    Extra filters and a time range are added on top, the way a dashboard
    filter would.
    """
    from superset.charts.schemas import ChartDataQueryContextSchema
    from superset.commands.chart.data.get_data_command import ChartDataCommand

    chart, err = _chart_or_error(chart_id)
    if err:
        return err
    if chart.query_context:
        context = json.loads(chart.query_context)
    else:
        form_data = {**json.loads(chart.params or "{}"), "viz_type": chart.viz_type}
        context = build_query_context(chart.datasource_id, form_data)
    context["force"] = False
    context["result_format"] = "json"
    context["result_type"] = "full"
    for query in context.get("queries", []):
        query["row_limit"] = row_limit
        if filters:
            query["filters"] = list(query.get("filters") or []) + list(filters)
        if time_range:
            query["time_range"] = time_range
    command = ChartDataCommand(ChartDataQueryContextSchema().load(context))
    command.validate()
    result = command.run()
    queries = (result or {}).get("queries") or []
    if not queries:
        return _error(f"Chart {chart_id} returned no query results")
    first = queries[0]
    if first.get("error"):
        return _error(str(first["error"]))
    rows = first.get("data") or []
    return {
        "ok": True,
        "chart_id": chart_id,
        "columns": first.get("colnames") or [],
        "row_count": first.get("rowcount", len(rows)),
        "rows": _jsonable(rows[:row_limit]),
    }


# ------------------------------------------------------------ dashboards


def _merged_metadata(dashboard: Any) -> dict[str, Any]:
    return json.loads(dashboard.json_metadata or "{}")


@tool(
    name="set_dashboard_layout",
    tags=["mutate"],
    class_permission_name="Dashboard",
    annotations=ToolAnnotations(title="Set a dashboard's layout, tabs, markdown and CSS", readOnlyHint=False, destructiveHint=False),
)
@_guarded
def set_dashboard_layout(
    dashboard_id: Annotated[int, Field(description="Dashboard id (you must own it)")],
    blocks: Annotated[list[dict[str, Any]] | None, Field(description=(
        "Layout from top to bottom. The grid is 12 columns wide; heights are 8 px units (50 is a normal chart). Blocks: "
        "{\"header\": \"Title\", \"size\": \"small|medium|large\"}; {\"markdown\": \"text\", \"height\": 20}; {\"divider\": true}; "
        "{\"chart\": 12, \"height\": 50}; {\"row\": [{\"chart\": 12, \"width\": 3, \"height\": 30}, {\"markdown\": \"..\", \"width\": 3}, "
        "{\"column\": [{\"chart\": 13}, {\"chart\": 14}], \"width\": 6}]}; {\"tabs\": [{\"title\": \"Overview\", \"blocks\": [...]}]}"
    ))] = None,
    position_json: Annotated[dict[str, Any] | None, Field(description="Raw Superset position_json instead of blocks")] = None,
    css: Annotated[str | None, Field(description="Dashboard CSS; omit to keep the current CSS")] = None,
    title: Annotated[str | None, Field(description="New dashboard title; omit to keep it")] = None,
    description: Annotated[str | None, Field(description="Dashboard description; omit to keep it, empty string clears it")] = None,
) -> dict[str, Any]:
    """Replace a dashboard's layout: rows, widths, heights, tabs, headers, markdown.

    Charts listed in the layout are attached to the dashboard; charts left out
    are removed from it (not deleted).
    """
    from superset.commands.dashboard.update import UpdateDashboardCommand
    from superset.daos.chart import ChartDAO

    if (blocks is None) == (position_json is None):
        return _error("give either blocks or position_json")
    dashboard, err = _dashboard_or_error(dashboard_id)
    if err:
        return err
    dashboard_title = title or dashboard.dashboard_title
    if blocks is not None:
        position, chart_ids = build_position(blocks, dashboard_title)
    else:
        position = dict(position_json or {})
        chart_ids = check_position(position)
        position.setdefault("DASHBOARD_VERSION_KEY", "v2")
        position["HEADER_ID"] = {"id": "HEADER_ID", "type": "HEADER", "meta": {"text": dashboard_title}}
    charts = {c.id: c for c in ChartDAO.find_by_ids(chart_ids)} if chart_ids else {}
    missing = [cid for cid in chart_ids if cid not in charts]
    if missing:
        return _error(f"Charts not found or not visible to you: {missing}")
    for node in position.values():
        if isinstance(node, dict) and node.get("type") == "CHART":
            node["meta"]["sliceName"] = charts[node["meta"]["chartId"]].slice_name

    metadata = _merged_metadata(dashboard)
    metadata["positions"] = position
    properties: dict[str, Any] = {
        "position_json": json.dumps(position),
        "json_metadata": json.dumps(metadata),
    }
    if css is not None:
        properties["css"] = css
    if title:
        properties["dashboard_title"] = title
    if description is not None:
        properties["description"] = description
    UpdateDashboardCommand(dashboard_id, properties).run()
    return {
        "ok": True,
        "dashboard_id": dashboard_id,
        "chart_ids": chart_ids,
        "url": f"{_base_url()}/superset/dashboard/{dashboard_id}/",
    }


@tool(
    name="set_dashboard_filters",
    tags=["mutate"],
    class_permission_name="Dashboard",
    annotations=ToolAnnotations(title="Set a dashboard's native filters", readOnlyHint=False, destructiveHint=False),
)
@_guarded
def set_dashboard_filters(
    dashboard_id: Annotated[int, Field(description="Dashboard id (you must own it)")],
    filters: Annotated[list[dict[str, Any]], Field(description=(
        "The full filter bar, in order. Each filter: {\"name\": \"Market\", \"type\": \"select|time|range|time_grain|time_column\", "
        "\"dataset_id\": 7, \"column\": \"market\", \"multi\": true, \"required\": false, \"default\": [\"EU\"] | \"Last month\" | [min, max], "
        "\"scope_chart_ids\": [..] or \"scope_dataset_ids\": [..], \"description\": \"..\"}. Without a scope, a select or range filter applies "
        "to charts whose dataset has that column, and a time filter to all charts. An empty list removes all filters."
    ))],
    cross_filters_enabled: Annotated[bool | None, Field(description="Turn cross-filtering between charts on or off; omit to keep")] = None,
) -> dict[str, Any]:
    """Replace a dashboard's native filter bar and the cross-filter setting.

    A filter that keeps its name keeps its id, so reports that use it stay linked.
    """
    from superset.commands.dashboard.update import UpdateDashboardCommand

    dashboard, err = _dashboard_or_error(dashboard_id)
    if err:
        return err
    metadata = _merged_metadata(dashboard)
    existing_ids = {
        f.get("name"): f.get("id")
        for f in metadata.get("native_filter_configuration") or []
        if f.get("name") and f.get("id")
    }
    slices = list(dashboard.slices)
    chart_ids = [s.id for s in slices]
    configuration = []
    for spec in filters:
        if not isinstance(spec, dict):
            return _error(f"filters must be objects, got {spec!r}")
        if spec.get("scope_chart_ids") is not None:
            unknown = [cid for cid in spec["scope_chart_ids"] if cid not in chart_ids]
            if unknown:
                return _error(f"filter '{spec.get('name')}': charts {unknown} are not on dashboard {dashboard_id}; place them with set_dashboard_layout first")
            scope = list(spec["scope_chart_ids"])
        elif spec.get("scope_dataset_ids") is not None:
            wanted = set(spec["scope_dataset_ids"])
            scope = [s.id for s in slices if s.datasource_id in wanted]
        elif spec.get("column") and str(spec.get("type", "")).lower() in ("select", "range"):
            column = spec["column"]
            scope = [
                s.id for s in slices
                if s.datasource is not None and column in {c.column_name for c in s.datasource.columns}
            ]
        else:
            scope = chart_ids
        if not scope:
            return _error(f"filter '{spec.get('name')}' would apply to no chart on dashboard {dashboard_id}; check its column, dataset or scope")
        configuration.append(build_native_filter(spec, chart_ids, scope, existing_ids.get(str(spec.get("name", "")).strip())))
    names = [f["name"] for f in configuration]
    if len(names) != len(set(names)):
        return _error("filter names must be unique on a dashboard")
    metadata["native_filter_configuration"] = configuration
    if cross_filters_enabled is not None:
        metadata["cross_filters_enabled"] = cross_filters_enabled
    UpdateDashboardCommand(dashboard_id, {"json_metadata": json.dumps(metadata)}).run()
    return {
        "ok": True,
        "dashboard_id": dashboard_id,
        "filters": [{"id": f["id"], "name": f["name"], "charts_in_scope": f["chartsInScope"]} for f in configuration],
        "cross_filters_enabled": metadata.get("cross_filters_enabled", True),
    }


# -------------------------------------------------------------- datasets


@tool(
    name="update_dataset",
    tags=["mutate"],
    class_permission_name="Dataset",
    annotations=ToolAnnotations(title="Edit a dataset's metrics, columns and time column", readOnlyHint=False, destructiveHint=False),
)
@_guarded
def update_dataset(
    dataset_id: Annotated[int, Field(description="Dataset id (you must own it)")],
    metrics: Annotated[list[dict[str, Any]] | None, Field(description=(
        "Saved metrics to add or change, matched by metric_name: [{\"metric_name\": \"kwh_per_100km\", "
        "\"expression\": \"SUM(kwh) * 100 / NULLIF(SUM(km), 0)\", \"verbose_name\": \"kWh/100 km\", \"d3format\": \",.1f\", \"description\": \"..\"}]"
    ))] = None,
    remove_metrics: Annotated[list[str] | None, Field(description="Metric names to remove")] = None,
    columns: Annotated[dict[str, dict[str, Any]] | None, Field(description=(
        "Column settings by column name: {\"started_at\": {\"is_dttm\": true, \"verbose_name\": \"Started\"}}. "
        "Editable: verbose_name, description, expression, filterable, groupby, is_dttm, python_date_format"
    ))] = None,
    main_dttm_col: Annotated[str | None, Field(description="Default time column")] = None,
    description: Annotated[str | None, Field(description="Dataset description")] = None,
) -> dict[str, Any]:
    """Add, change or remove a dataset's saved metrics; edit column settings and the default time column."""
    from superset.commands.dataset.update import UpdateDatasetCommand

    dataset, err = _dataset_or_error(dataset_id)
    if err:
        return err
    properties: dict[str, Any] = {}
    if metrics is not None or remove_metrics:
        current = {
            m.metric_name: {f: getattr(m, f) for f in _METRIC_FIELDS if getattr(m, f, None) is not None}
            for m in dataset.metrics
        }
        for name in remove_metrics or []:
            if name not in current:
                return _error(f"Metric {name!r} is not on dataset {dataset_id}")
            current.pop(name)
        for metric in metrics or []:
            name = metric.get("metric_name")
            if not name or not (metric.get("expression") or name in current):
                return _error(f"Each new metric needs metric_name and expression: {metric!r}")
            unknown = set(metric) - set(_METRIC_FIELDS) - {"id"}
            if unknown:
                return _error(f"Unknown metric fields {sorted(unknown)}; allowed: {list(_METRIC_FIELDS[1:])}")
            current[name] = {**current.get(name, {}), **{k: v for k, v in metric.items() if k != "id"}}
        properties["metrics"] = list(current.values())
    known_columns = {c.column_name for c in dataset.columns}
    if columns:
        unknown_cols = set(columns) - known_columns
        if unknown_cols:
            return _error(f"Columns not on dataset {dataset_id}: {sorted(unknown_cols)}")
        rows = []
        for column in dataset.columns:
            row = {f: getattr(column, f) for f in _COLUMN_FIELDS if getattr(column, f, None) is not None}
            changes = columns.get(column.column_name) or {}
            bad = set(changes) - _COLUMN_EDITABLE
            if bad:
                return _error(f"Column {column.column_name}: cannot edit {sorted(bad)}; editable: {sorted(_COLUMN_EDITABLE)}")
            rows.append({**row, **changes})
        properties["columns"] = rows
    if main_dttm_col is not None:
        if main_dttm_col not in known_columns:
            return _error(f"Column {main_dttm_col!r} is not on dataset {dataset_id}")
        properties["main_dttm_col"] = main_dttm_col
    if description is not None:
        properties["description"] = description
    if not properties:
        return _error("nothing to change")
    updated = UpdateDatasetCommand(dataset_id, properties).run()
    return {
        "ok": True,
        "dataset_id": dataset_id,
        "metrics": sorted(m.metric_name for m in updated.metrics),
        "main_dttm_col": updated.main_dttm_col,
    }


# --------------------------------------------------------------- deletes


def _delete(kind: str, ids: list[int], confirm: bool) -> dict[str, Any]:
    from superset import security_manager
    from superset.commands.chart.delete import DeleteChartCommand
    from superset.commands.dashboard.delete import DeleteDashboardCommand
    from superset.commands.dataset.delete import DeleteDatasetCommand
    from superset.daos.chart import ChartDAO
    from superset.daos.dashboard import DashboardDAO
    from superset.daos.dataset import DatasetDAO
    from superset.exceptions import SupersetSecurityException

    dao, command, label = {
        "chart": (ChartDAO, DeleteChartCommand, lambda o: o.slice_name),
        "dashboard": (DashboardDAO, DeleteDashboardCommand, lambda o: o.dashboard_title),
        "dataset": (DatasetDAO, DeleteDatasetCommand, lambda o: o.table_name),
    }[kind]
    if not ids:
        return _error(f"give at least one {kind} id")
    found = {o.id: o for o in dao.find_by_ids(ids)}
    missing = [i for i in ids if i not in found]
    if missing:
        return _error(f"{kind.capitalize()}s not found or not visible to you: {missing}")
    not_owned = []
    for obj in found.values():
        try:
            security_manager.raise_for_ownership(obj)
        except SupersetSecurityException:
            not_owned.append(obj.id)
    if not_owned:
        return _error(f"You do not own these {kind}s, so you cannot delete them: {not_owned}")
    targets = [{"id": i, "name": label(found[i])} for i in ids]
    if kind == "dataset":
        from superset import db
        from superset.models.slice import Slice

        in_use = (
            db.session.query(Slice.id)
            .filter(Slice.datasource_type == "table", Slice.datasource_id.in_(ids))
            .all()
        )
        if in_use:
            return _error(
                "Datasets still used by charts; delete or move those charts first",
                charts=sorted({row.id for row in in_use}),
            )
    if not confirm:
        return {"ok": True, "deleted": False, "would_delete": targets, "note": "call again with confirm=true to delete"}
    command(ids).run()
    return {"ok": True, "deleted": True, kind + "s": targets}


@tool(
    name="delete_charts",
    tags=["mutate"],
    class_permission_name="Chart",
    annotations=ToolAnnotations(title="Delete charts you own", readOnlyHint=False, destructiveHint=True),
)
@_guarded
def delete_charts(
    chart_ids: Annotated[list[int], Field(description="Chart ids")],
    confirm: Annotated[bool, Field(description="false lists what would be deleted; true deletes")] = False,
) -> dict[str, Any]:
    """Delete charts you own. Without confirm=true it only lists what would go."""
    return _delete("chart", chart_ids, confirm)


@tool(
    name="delete_dashboards",
    tags=["mutate"],
    class_permission_name="Dashboard",
    annotations=ToolAnnotations(title="Delete dashboards you own", readOnlyHint=False, destructiveHint=True),
)
@_guarded
def delete_dashboards(
    dashboard_ids: Annotated[list[int], Field(description="Dashboard ids")],
    confirm: Annotated[bool, Field(description="false lists what would be deleted; true deletes")] = False,
) -> dict[str, Any]:
    """Delete dashboards you own (their charts stay). Without confirm=true it only lists what would go."""
    return _delete("dashboard", dashboard_ids, confirm)


@tool(
    name="delete_datasets",
    tags=["mutate"],
    class_permission_name="Dataset",
    annotations=ToolAnnotations(title="Delete datasets you own", readOnlyHint=False, destructiveHint=True),
)
@_guarded
def delete_datasets(
    dataset_ids: Annotated[list[int], Field(description="Dataset ids")],
    confirm: Annotated[bool, Field(description="false lists what would be deleted; true deletes")] = False,
) -> dict[str, Any]:
    """Delete datasets you own that no chart uses. The warehouse table is not touched.

    Without confirm=true it only lists what would go.
    """
    return _delete("dataset", dataset_ids, confirm)

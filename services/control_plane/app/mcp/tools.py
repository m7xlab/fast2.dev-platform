"""MCP tool catalogue. Every tool is a thin wrapper over an existing REST route."""
from __future__ import annotations

from typing import Any, Literal
from urllib.parse import quote

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from app.mcp.client import call_api, clamp, matches, page, pick, render

READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)

ProjectSection = Literal[
    "summary", "info", "status", "variables", "profiles", "owner",
    "airbyte", "airflow", "dates", "packages", "validation-summary",
]
ResourceKind = Literal["models", "sources", "seeds", "snapshots", "tests", "tasks"]
InitOperator = Literal["k8s", "gke", "api", "bash"]
QualityReport = Literal[
    "overview", "tests", "tests_history", "monitored", "tables_index", "schema_changes", "metadata", "table_samples",
]
FinopsFilter = Literal["range", "date_from", "date_to", "project", "user", "model", "time_zone"]
NotificationChannel = Literal["webhook", "email"]

MAX_NAMES = 200
_NODE_STUB = ("id", "name", "resource_type", "database", "schema", "description")


def _seg(value: str) -> str:
    return quote(str(value), safe="")


def _filtered(data: Any, search: str | None, limit: int, label: str = "items") -> Any:
    """Filter + cap the list(s) in a payload without reshaping it."""
    if isinstance(data, list):
        return page([i for i in data if matches(i, search)], limit, label)
    if isinstance(data, dict):
        out: dict[str, Any] = {}
        for key, value in data.items():
            if isinstance(value, list) and (search or len(value) > limit):
                kept = [i for i in value if matches(i, search)]
                out[key] = kept[:limit]
                if len(kept) > limit:
                    out[f"{key}_truncated"] = f"showing {limit} of {len(kept)}"
            else:
                out[key] = value
        return out
    return data


def _window(items: list[Any], offset: int, limit: int, label: str) -> dict[str, Any]:
    """One page of *items* with an explicit ``next_offset`` so every item stays reachable."""
    start = max(0, int(offset or 0))
    chunk = items[start:start + limit]
    out: dict[str, Any] = {"total": len(items), "offset": start, label: chunk}
    if start + limit < len(items):
        out["next_offset"] = start + limit
    return out


def _catalog_doc_path(project: str, doc: str) -> str:
    return f"/api/f2dc/projects/{_seg(project)}/api/v1/{doc}.json"


async def _catalog_doc(ctx: Context, project: str, doc: str) -> dict[str, Any]:
    try:
        data = await call_api(ctx, "GET", _catalog_doc_path(project, doc))
    except ToolError as exc:
        if "(404)" in str(exc):
            raise ToolError(
                f"project {project!r} has no {doc}.json yet: rebuild its catalog with regenerate_catalog"
            ) from exc
        raise
    return data if isinstance(data, dict) else {}


def _impact(lineage: dict[str, Any], start: str, direction: str, depth: int) -> list[dict[str, Any]]:
    adjacency = lineage.get("children" if direction == "downstream" else "parents") or {}
    seen = {start}
    frontier = [start]
    out: list[dict[str, Any]] = []
    for level in range(1, depth + 1):
        nxt: list[str] = []
        for node in frontier:
            for other in adjacency.get(node) or []:
                if other in seen:
                    continue
                seen.add(other)
                nxt.append(other)
                out.append({"id": other, "distance": level, "via": node})
        if not nxt:
            break
        frontier = nxt
    return out


def _init_fields(operator: str) -> list[dict[str, Any]]:
    from app.schemas import dbt_init as schemas

    model = {
        "k8s": schemas.K8sOperatorInput,
        "gke": schemas.GkeOperatorInput,
        "api": schemas.ApiOperatorInput,
        "bash": schemas.BashOperatorInput,
    }[operator]
    schema = model.model_json_schema()
    required = set(schema.get("required", []))
    fields = []
    for name, spec in schema.get("properties", {}).items():
        kind = spec.get("type") or "/".join(
            str(o.get("type") or o.get("$ref", "").rsplit("/", 1)[-1]) for o in spec.get("anyOf", [])
        )
        field: dict[str, Any] = {"name": name, "type": kind, "required": name in required}
        if "default" in spec and spec["default"] is not None:
            field["default"] = spec["default"]
        if "enum" in spec:
            field["enum"] = spec["enum"]
        fields.append(field)
    return fields


def register_tools(server: MCPServer) -> None:  # noqa: C901, PLR0915
    # ------------------------------------------------------------ platform

    @server.tool(annotations=READ)
    async def platform_overview(ctx: Context) -> str:
        """List the platform modules and navigation links (deployed services and their URLs) visible to the signed-in user."""
        modules = await call_api(ctx, "GET", "/api/modules")
        nav = await call_api(ctx, "GET", "/api/nav")
        return render({"modules": modules, "navigation": nav})

    @server.tool(annotations=READ)
    async def get_platform_stats(
        ctx: Context, source: str | None = None, search: str | None = None, limit: int = 50
    ) -> str:
        """Read-only platform analytics behind the landing page tiles: Airflow DAG and task runs, CI/CD workflow runs, data-quality and catalog runs, streaming pipelines and users. `source` is one of airflow, f2dq, f2dc, streaming, users, cicd (omit for a summary of all). Each metric has labelled series; filter series by `search` and cap them per metric with `limit`."""
        params = {"source": source} if source else None
        data = await call_api(ctx, "GET", "/api/stats/platform", params=params)
        cap = clamp(limit)
        for src in (data.get("sources") or {}).values() if isinstance(data, dict) else []:
            for metric in src.get("metrics", []):
                series = [row for row in metric.get("series", []) if matches(row, search)]
                metric["series_total"] = len(series)
                metric["series"] = series[:cap] if source else series[: min(cap, 5)]
        return render(data)

    @server.tool(annotations=READ)
    async def get_finops_report(
        ctx: Context,
        report: str = "summary",
        filters: dict[FinopsFilter, str] | None = None,
        search: str | None = None,
        limit: int = 50,
    ) -> str:
        """Read-only warehouse cost analytics (FinOps). `report` is 'config' (mode, time zone, available view names, last monitoring run), 'filters' (allowed project/user/model values), 'summary' (totals for the period) or the name of a view listed by 'config'. `filters` accepts range ('7d', '30d', '90d') or date_from/date_to (YYYY-MM-DD), project, user, model and time_zone."""
        params = {k: v for k, v in (filters or {}).items() if v not in (None, "")}
        if report in ("config", "filters", "summary"):
            data = await call_api(ctx, "GET", f"/api/stats/finops/{report}", params=params or None)
            return render(_filtered(data, search, clamp(limit), report))
        data = await call_api(ctx, "GET", f"/api/stats/finops/views/{_seg(report)}", params=params or None)
        return render(_filtered(data, search, clamp(limit), "rows"))

    # ---------------------------------------------------------- dbt: read

    @server.tool(annotations=READ)
    async def list_dbt_projects(ctx: Context, search: str | None = None, limit: int = 50) -> str:
        """List the dbt projects in the data-model repository with level, owner and status."""
        data = await call_api(ctx, "GET", "/api/dbt/manage/projects")
        return render(_filtered(data, search, clamp(limit), "projects"))

    @server.tool(annotations=READ)
    async def get_dbt_project(ctx: Context, name: str, section: ProjectSection = "summary") -> str:
        """Read one section of a dbt project: summary, info, status (git/CI/deployment state), variables, profiles, owner, airbyte, airflow, dates, packages or validation-summary."""
        data = await call_api(ctx, "GET", f"/api/dbt/manage/projects/{_seg(name)}/{section}")
        return render(data)

    @server.tool(annotations=READ)
    async def list_dbt_project_resources(
        ctx: Context, name: str, kind: ResourceKind = "models", search: str | None = None, limit: int = 50
    ) -> str:
        """List a dbt project's models, sources, seeds, snapshots, tests or Airflow tasks; filter with a case-insensitive search."""
        data = await call_api(ctx, "GET", f"/api/dbt/manage/projects/{_seg(name)}/{kind}")
        return render(_filtered(data, search, clamp(limit), kind))

    @server.tool(annotations=READ)
    async def get_dbt_project_health(ctx: Context, name: str) -> str:
        """Aggregate health for one dbt project: catalog (f2dc), data quality (f2dq) and compile-engine state in a single response."""
        data = await call_api(ctx, "GET", f"/api/dbt/projects/{_seg(name)}")
        return render(_filtered(data, None, 25))

    @server.tool(annotations=READ)
    async def get_dbt_project_changes(ctx: Context, name: str, limit: int = 20) -> str:
        """Recent change/publish history of a dbt project (who changed what, branch, pull request)."""
        data = await call_api(
            ctx, "GET", f"/api/dbt/manage/projects/{_seg(name)}/changes", params={"limit": max(1, min(limit, 100))}
        )
        return render(data)

    @server.tool(annotations=READ)
    async def get_dbt_compile_status(ctx: Context, name: str) -> str:
        """Status of the last dbt compile for a project (the compile feeds the catalog and quality reports)."""
        return render(await call_api(ctx, "GET", f"/api/dbt/projects/{_seg(name)}/compile-status"))

    @server.tool(annotations=READ)
    async def get_dbt_project_file(ctx: Context, name: str, file_id: str) -> str:
        """Read an editable configuration file of a dbt project (for example dbt_project.yml); returns content and the base_sha needed to stage an edit. File ids come from get_dbt_project(section='summary')."""
        return render(await call_api(ctx, "GET", f"/api/dbt/manage/projects/{_seg(name)}/files/{_seg(file_id)}"))

    @server.tool(annotations=READ)
    async def list_dbt_project_drafts(ctx: Context, name: str) -> str:
        """List the signed-in user's staged (unpublished) configuration edits for a dbt project."""
        return render(await call_api(ctx, "GET", f"/api/dbt/manage/projects/{_seg(name)}/drafts"))

    # --------------------------------------------------------- dbt: write

    @server.tool(annotations=READ)
    async def get_dbt_init_options(ctx: Context, operator: InitOperator = "k8s") -> str:
        """Platform defaults (warehouse, GCP project, repository, enabled operators, allowed levels/schedules) and the accepted fields for init_dbt_project with the given operator."""
        defaults = await call_api(ctx, "GET", "/api/dbt/init/platform-defaults")
        return render({"defaults": defaults, "operator": operator, "fields": _init_fields(operator)})

    @server.tool(annotations=READ)
    async def list_airbyte_connections(ctx: Context) -> str:
        """Airbyte workspace id and connections that can be attached to a new dbt project (airbyte_connection_id in init_dbt_project)."""
        return render(await call_api(ctx, "GET", "/api/dbt/init/airbyte/connections"))

    @server.tool(annotations=WRITE)
    async def init_dbt_project(ctx: Context, config: dict[str, Any], operator: InitOperator = "k8s") -> str:
        """CHANGES STATE: initialise a new dbt project (generates the project and its Airflow DAG, pushes a branch to the data-model repository). `config` takes the fields from get_dbt_init_options; required: dbt_project_name, dbt_project_owner, project_level, workload_platform, branch_name."""
        data = await call_api(ctx, "POST", f"/api/dbt/init/{operator}", body={**config, "operator": operator})
        return render(pick(data, ("success", "dbt_project_name", "branch_name", "branch_url", "error_message")) or data)

    @server.tool(annotations=WRITE)
    async def stage_dbt_project_file_edit(
        ctx: Context,
        name: str,
        file_id: str,
        raw: str | None = None,
        patches: list[dict[str, Any]] | None = None,
        base_sha: str | None = None,
    ) -> str:
        """CHANGES STATE: stage a draft edit of a dbt project configuration file (nothing reaches git until publish_dbt_project_changes). Pass either `raw` (full new file content) or `patches`, plus the `base_sha` from get_dbt_project_file."""
        if raw is None and not patches:
            raise ToolError("provide either raw or patches")
        body = {"raw": raw, "patches": patches, "base_sha": base_sha}
        return render(
            await call_api(ctx, "PUT", f"/api/dbt/manage/projects/{_seg(name)}/files/{_seg(file_id)}", body=body)
        )

    @server.tool(annotations=READ)
    async def validate_dbt_project_file(ctx: Context, name: str, file_id: str) -> str:
        """Validate a staged draft (YAML lint + project rules) before publishing."""
        return render(
            await call_api(ctx, "POST", f"/api/dbt/manage/projects/{_seg(name)}/validate", body={"file_id": file_id})
        )

    @server.tool(annotations=WRITE)
    async def discard_dbt_project_draft(ctx: Context, name: str, file_id: str) -> str:
        """CHANGES STATE: discard the signed-in user's staged draft for one configuration file."""
        return render(
            await call_api(ctx, "DELETE", f"/api/dbt/manage/projects/{_seg(name)}/drafts/{_seg(file_id)}")
        )

    @server.tool(annotations=WRITE)
    async def publish_dbt_project_changes(
        ctx: Context, name: str, message: str | None = None, branch: str | None = None, create_pr: bool = True
    ) -> str:
        """CHANGES STATE: commit the staged drafts of a dbt project to a branch in the data-model repository and (by default) open a pull request."""
        body = {"branch": branch, "message": message, "create_pr": create_pr}
        return render(await call_api(ctx, "POST", f"/api/dbt/manage/projects/{_seg(name)}/publish", body=body))

    @server.tool(annotations=WRITE)
    async def update_dbt_project_variables(ctx: Context, name: str, variables: dict[str, Any]) -> str:
        """CHANGES STATE: update the Airflow/dbt variables of a dbt project (read them first with get_dbt_project(section='variables'))."""
        return render(
            await call_api(
                ctx, "POST", f"/api/dbt/manage/projects/{_seg(name)}/variables", body={"variables": variables}
            )
        )

    @server.tool(annotations=WRITE)
    async def update_dbt_project_owner(ctx: Context, name: str, owner: str) -> str:
        """CHANGES STATE: set the owner of a dbt project."""
        return render(
            await call_api(ctx, "POST", f"/api/dbt/manage/projects/{_seg(name)}/owner", body={"owner": owner})
        )

    @server.tool(annotations=WRITE)
    async def run_dbt_project(ctx: Context, name: str, conf: dict[str, Any] | None = None) -> str:
        """CHANGES STATE: trigger the project's Airflow DAG run (executes the dbt pipeline against the warehouse). Optional `conf` is passed to the DAG run."""
        return render(await call_api(ctx, "POST", f"/api/dbt/manage/projects/{_seg(name)}/run", body={"conf": conf}))

    @server.tool(annotations=WRITE)
    async def refresh_dbt_project(ctx: Context, name: str) -> str:
        """CHANGES STATE: re-sync a dbt project's checkout in the control plane from the data-model repository."""
        return render(await call_api(ctx, "POST", f"/api/dbt/manage/projects/{_seg(name)}/refresh"))

    @server.tool(annotations=WRITE)
    async def compile_dbt_project(ctx: Context, name: str) -> str:
        """CHANGES STATE (admin only): start a dbt compile for a project; poll get_dbt_compile_status for the result."""
        return render(await call_api(ctx, "POST", f"/api/dbt/projects/{_seg(name)}/compile"))

    @server.tool(annotations=WRITE)
    async def update_dbt_project_profiles(ctx: Context, name: str, profiles: dict[str, Any]) -> str:
        """CHANGES STATE: replace the profiles.yml content of a dbt project (read it first with get_dbt_project(section='profiles') and send back the full document)."""
        return render(
            await call_api(ctx, "POST", f"/api/dbt/manage/projects/{_seg(name)}/profiles", body={"profiles": profiles})
        )

    @server.tool(annotations=WRITE)
    async def rename_dbt_project(
        ctx: Context, name: str, new_name: str, keep_original: bool = False, create_pr: bool = True
    ) -> str:
        """CHANGES STATE: rename a dbt project (folder, dbt_project.yml name and profile name) on a branch of the data-model repository, by default with a pull request; the rename takes effect when it is merged. keep_original=true copies instead of moving."""
        body = {"new_name": new_name, "keep_original": keep_original, "create_pr": create_pr}
        return render(await call_api(ctx, "POST", f"/api/dbt/manage/projects/{_seg(name)}/rename", body=body))

    @server.tool(annotations=WRITE)
    async def refresh_dbt_project_schema(ctx: Context, name: str) -> str:
        """CHANGES STATE: regenerate a project's sources and staging models from its Airbyte connection (use after the connection gained or lost streams/columns)."""
        return render(await call_api(ctx, "POST", f"/api/dbt/manage/projects/{_seg(name)}/refresh-schema"))

    @server.tool(annotations=WRITE)
    async def refresh_dbt_repository(ctx: Context) -> str:
        """CHANGES STATE: re-sync the whole data-model repository checkout in the control plane (all projects)."""
        return render(await call_api(ctx, "POST", "/api/dbt/manage/repository/refresh"))

    @server.tool(annotations=DESTRUCTIVE)
    async def delete_dbt_project(ctx: Context, name: str) -> str:
        """CHANGES STATE: delete a dbt project's working copy from the control plane. The project stays in the data-model repository and its warehouse tables are not dropped; a later CI sync or repository refresh brings it back."""
        await call_api(ctx, "DELETE", f"/api/dbt/manage/projects/{_seg(name)}")
        return render({"status": "deleted", "project": name})

    # ------------------------------------------------------- data quality

    @server.tool(annotations=READ)
    async def list_quality_projects(ctx: Context) -> str:
        """List data-quality (f2dq) projects with alert, anomaly, schema-change and test counts and last-run time."""
        return render(_filtered(await call_api(ctx, "GET", "/api/f2dq/projects"), None, 200, "projects"))

    @server.tool(annotations=READ)
    async def get_quality_report(
        ctx: Context, name: str, report: QualityReport = "overview", search: str | None = None, limit: int = 50
    ) -> str:
        """Read a data-quality report for one project: overview (summary), tests (latest results), tests_history, monitored (monitored tables/metrics), tables_index, schema_changes, metadata or table_samples (sample rows; empty with a 'Disabled by Administrator' message when an administrator switched them off). Lists are filtered by `search` and capped by `limit`."""
        data = await call_api(ctx, "GET", f"/api/f2dq/projects/{_seg(name)}/{report}", params={"warmup": 1})
        return render(_filtered(data, search, clamp(limit), report))

    @server.tool(annotations=READ)
    async def list_quality_alerts(
        ctx: Context,
        project: str | None = None,
        alert_type: str | None = None,
        search: str | None = None,
        limit: int = 50,
    ) -> str:
        """List data-quality alerts (anomalies, failed tests, schema changes) for one project or across all projects; filter by alert_type (e.g. 'anomaly', 'test', 'schema_change') and search text."""
        if project:
            data = await call_api(ctx, "GET", f"/api/f2dq/projects/{_seg(project)}/alerts", params={"warmup": 1})
            if isinstance(data, dict):
                data = [
                    {"type": kind, **item}
                    for kind, items in data.items()
                    if isinstance(items, list)
                    for item in items
                    if isinstance(item, dict)
                ]
        else:
            data = await call_api(ctx, "GET", "/api/f2dq/alerts")
        items = data if isinstance(data, list) else []
        if alert_type:
            wanted = alert_type.lower()
            items = [i for i in items if wanted in str(i.get("type", "")).lower()]
        counts: dict[str, int] = {}
        for item in items:
            key = str(item.get("type", "unknown"))
            counts[key] = counts.get(key, 0) + 1
        out = page([i for i in items if matches(i, search)], clamp(limit), "alerts")
        out["by_type"] = counts
        return render(out)

    @server.tool(annotations=READ)
    async def list_quality_runs(ctx: Context, limit: int = 20) -> str:
        """Recent data-quality report generation runs across all projects (status, duration, trigger)."""
        return render(await call_api(ctx, "GET", "/api/f2dq/runs", params={"limit": clamp(limit, 20)}))

    @server.tool(annotations=WRITE)
    async def regenerate_quality_report(
        ctx: Context,
        name: str,
        start_date: str | None = None,
        end_date: str | None = None,
        interval: str | None = None,
    ) -> str:
        """CHANGES STATE: regenerate the data-quality report of a project ('Run now'); follow progress with get_quality_regen_status. Optional window: start_date and end_date (YYYY-MM-DD) and interval (e.g. 'days:1'); the default is the current month."""
        body = {k: v for k, v in {"start_date": start_date, "end_date": end_date, "interval": interval}.items() if v}
        return render(await call_api(ctx, "POST", f"/api/f2dq/projects/{_seg(name)}/regenerate", body=body or None))

    @server.tool(annotations=READ)
    async def get_quality_regen_status(ctx: Context, name: str) -> str:
        """Progress/state of the data-quality report regeneration for a project."""
        return render(await call_api(ctx, "GET", f"/api/f2dq/projects/{_seg(name)}/regen-status"))

    @server.tool(annotations=WRITE)
    async def update_quality_settings(
        ctx: Context,
        name: str,
        cron: str | None = None,
        enabled: bool | None = None,
        table_samples_enabled: bool | None = None,
    ) -> str:
        """CHANGES STATE (admin only): change a project's data-quality settings. `cron` is a 5-field cron expression (UTC) for scheduled runs and `enabled` switches that schedule on or off (off keeps the project enrolled; it then only runs on demand). `table_samples_enabled` switches sample rows on or off for everyone, people and agents alike: switching off removes the stored samples at once, switching on brings them back with the next run."""
        body = {
            k: v
            for k, v in {"cron": cron, "enabled": enabled, "table_samples_enabled": table_samples_enabled}.items()
            if v is not None
        }
        if not body:
            raise ToolError("give at least one of: cron, enabled, table_samples_enabled")
        return render(await call_api(ctx, "PATCH", f"/api/f2dq/projects/{_seg(name)}/settings", body=body))

    @server.tool(annotations=WRITE)
    async def scan_quality_projects(ctx: Context, name: str | None = None) -> str:
        """CHANGES STATE (admin only): re-scan the dbt projects on disk and enrol or update data-quality projects (one project when `name` is given, otherwise all, which also reinstalls the schedules)."""
        path = f"/api/f2dq/projects/{_seg(name)}/scan" if name else "/api/f2dq/scan-all"
        return render(await call_api(ctx, "POST", path))

    @server.tool(annotations=DESTRUCTIVE)
    async def remove_quality_project(ctx: Context, name: str, purge_reports: bool = True) -> str:
        """CHANGES STATE (admin only): remove a project from Data Quality: its run history, its working copy in the control plane and (by default) its generated reports are deleted. The project stays in the data-model repository; a later CI sync enrols it again."""
        return render(
            await call_api(
                ctx, "DELETE", f"/api/f2dq/projects/{_seg(name)}", params={"purge_reports": purge_reports}
            )
        )

    @server.tool(annotations=READ)
    async def get_quality_notifications(ctx: Context) -> str:
        """(admin only) Data-quality notification settings: webhook and email channels, their event types and whether SMTP is configured. The webhook URL is masked."""
        return render(await call_api(ctx, "GET", "/api/f2dq/notifications"))

    @server.tool(annotations=WRITE)
    async def update_quality_notifications(ctx: Context, webhook: dict[str, Any], email: dict[str, Any]) -> str:
        """CHANGES STATE (admin only): replace the data-quality notification settings. webhook: {enabled, url (omit to keep the stored one), clear_url, events}; email: {enabled, recipients, events}. Read the current values and event types first with get_quality_notifications."""
        return render(await call_api(ctx, "PUT", "/api/f2dq/notifications", body={"webhook": webhook, "email": email}))

    @server.tool(annotations=WRITE)
    async def send_quality_test_notification(ctx: Context, channel: NotificationChannel) -> str:
        """CHANGES STATE (admin only): send a test data-quality notification through the webhook or email channel."""
        return render(await call_api(ctx, "POST", "/api/f2dq/notifications/test", body={"channel": channel}))

    # ------------------------------------------------------- data catalog

    @server.tool(annotations=READ)
    async def list_catalog_projects(ctx: Context) -> str:
        """List data-catalog (f2dc) projects with model/column counts and last build time."""
        return render(_filtered(await call_api(ctx, "GET", "/api/f2dc/projects"), None, 200, "projects"))

    @server.tool(annotations=READ)
    async def search_catalog(
        ctx: Context, project: str, query: str | None = None, resource_type: str | None = None, limit: int = 25
    ) -> str:
        """Search a project's data catalog for models, sources, seeds, snapshots or exposures by name/description/schema; returns node ids for get_catalog_node."""
        index = await call_api(ctx, "GET", f"/api/f2dc/projects/{_seg(project)}/api/v1/index.json")
        nodes = index.get("nodes", []) if isinstance(index, dict) else []
        if resource_type:
            nodes = [n for n in nodes if str(n.get("resource_type", "")).lower() == resource_type.lower()]
        stubs = [pick(n, _NODE_STUB) for n in nodes if matches(pick(n, _NODE_STUB), query)]
        for stub in stubs:
            if isinstance(stub.get("description"), str) and len(stub["description"]) > 240:
                stub["description"] = stub["description"][:240] + "…"
        out = page(stubs, clamp(limit, 25), "nodes")
        if isinstance(index, dict):
            out["counts"] = index.get("counts")
            out["generated_at"] = index.get("generated_at")
        return render(out)

    @server.tool(annotations=READ)
    async def get_catalog_node(ctx: Context, project: str, node_id: str, include_code: bool = False) -> str:
        """Full catalog record for one node: description, columns, tags, upstream (depends_on) and downstream (referenced_by) lineage; set include_code for raw/compiled SQL."""
        node = await call_api(
            ctx, "GET", f"/api/f2dc/projects/{_seg(project)}/api/v1/nodes/{_seg(node_id)}.json"
        )
        if isinstance(node, dict):
            node = {k: v for k, v in node.items() if k not in ("$schema", "columnLineage", "column_referenced_by")}
            if not include_code:
                node.pop("raw_code", None)
                node.pop("compiled_code", None)
        return render(node)

    @server.tool(annotations=READ)
    async def get_catalog_project_brief(ctx: Context, project: str) -> str:
        """START HERE to understand a dbt project: one document with its layers and key models, sources, declared relationships, test coverage and failing tests, health-check scores per dimension, semantic layer, exposures, project conventions (layer folders, prefixes, thresholds) and known gaps. Lists are ranked and capped; drill down with get_catalog_health, get_catalog_tests, get_catalog_relationships, get_catalog_semantic_layer, get_catalog_impact, search_catalog and get_catalog_node."""
        return render(await _catalog_doc(ctx, project, "brief"))

    @server.tool(annotations=READ)
    async def get_catalog_health(
        ctx: Context,
        project: str,
        dimension: str | None = None,
        rule: str | None = None,
        node: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> str:
        """Health-check findings of a project (dimensions: testing, documentation, modeling, structure, performance, governance). Without filters returns per-dimension score, issues and rule counts; filter by dimension, rule or node (id or name fragment) to list findings, paged with offset/next_offset."""
        health = await _catalog_doc(ctx, project, "health")
        dimensions = health.get("dimensions") or {}
        if not (dimension or rule or node):
            summary = {}
            for key, section in dimensions.items():
                issues, checked = int(section.get("issues") or 0), int(section.get("checked") or 0)
                rules: dict[str, int] = {}
                for f in section.get("findings") or []:
                    rules[f.get("rule", "")] = rules.get(f.get("rule", ""), 0) + 1
                summary[key] = {
                    "score": max(0, round((1 - issues / checked) * 100)) if checked else 100,
                    "issues": issues,
                    "checked": checked,
                    "rules": rules,
                }
            return render({"dimensions": summary, "note": health.get("note") or ""})
        findings = []
        for key, section in dimensions.items():
            if dimension and key != dimension:
                continue
            for f in section.get("findings") or []:
                if rule and f.get("rule") != rule:
                    continue
                if node and node.lower() not in str(f.get("node", "")).lower():
                    continue
                findings.append({"dimension": key, **{k: v for k, v in f.items() if k != "docs_url"}})
        return render(_window(findings, offset, clamp(limit), "findings"))

    @server.tool(annotations=READ)
    async def get_catalog_tests(
        ctx: Context,
        project: str,
        node: str | None = None,
        untested_only: bool = False,
        failing_only: bool = False,
        offset: int = 0,
        limit: int = 25,
    ) -> str:
        """Data tests, unit tests, column test coverage and last run status per model/seed/snapshot/source. Without filters returns the project summary plus the first page; filter by node (id or name fragment), untested_only or failing_only; paged with offset/next_offset."""
        doc = await _catalog_doc(ctx, project, "tests")
        items = doc.get("nodes") or []
        if node:
            items = [i for i in items if node.lower() in str(i.get("node", "")).lower()]
        if untested_only:
            items = [i for i in items if not i.get("data_tests") and not i.get("unit_tests")]
        if failing_only:
            items = [i for i in items if i.get("failing")]
        out = _window(items, offset, clamp(limit, 25), "nodes")
        out["summary"] = doc.get("summary") or {}
        return render(out)

    @server.tool(annotations=READ)
    async def get_catalog_relationships(
        ctx: Context, project: str, node: str | None = None, offset: int = 0, limit: int = 100
    ) -> str:
        """Declared relationships between models (from relationships tests, model contracts and semantic entities): from/to model, columns, cardinality and where it is declared. Filter by node (id or name fragment) to get one model's relationships in both directions; paged with offset/next_offset."""
        doc = await _catalog_doc(ctx, project, "erd")
        items = doc.get("relationships") or []
        if node:
            needle = node.lower()
            items = [i for i in items if needle in str(i.get("from", "")).lower() or needle in str(i.get("to", "")).lower()]
        out = _window(items, offset, clamp(limit, 100), "relationships")
        out["enabled"] = doc.get("enabled")
        out["algorithms"] = doc.get("algorithms") or []
        return render(out)

    @server.tool(annotations=READ)
    async def get_catalog_semantic_layer(
        ctx: Context,
        project: str,
        kind: Literal["semantic_models", "metrics", "saved_queries"] | None = None,
        name: str | None = None,
        offset: int = 0,
        limit: int = 25,
    ) -> str:
        """Semantic layer of a project: semantic models (backing model, entities, dimensions, measures), metrics (type, inputs, filter) and saved queries. Without kind returns the summary and names; with kind lists full definitions, filtered by name fragment and paged with offset/next_offset."""
        doc = await _catalog_doc(ctx, project, "semantic")
        if kind is None:
            return render({
                "summary": doc.get("summary") or {},
                **{
                    k: [i.get("name") for i in doc.get(k) or [] if matches(i.get("name"), name)][:MAX_NAMES]
                    for k in ("semantic_models", "metrics", "saved_queries")
                },
            })
        items = [i for i in doc.get(kind) or [] if not name or name.lower() in str(i.get("name", "")).lower()]
        return render(_window(items, offset, clamp(limit, 25), kind))

    @server.tool(annotations=READ)
    async def get_catalog_impact(
        ctx: Context,
        project: str,
        node_id: str,
        direction: Literal["downstream", "upstream"] = "downstream",
        depth: int = 10,
        include_tests: bool = False,
        offset: int = 0,
        limit: int = 100,
    ) -> str:
        """What a change affects (downstream) or what a node is built from (upstream), across several lineage steps. Each hop lists the node, its distance and the node it was reached through; tests are left out unless include_tests is set. Use the full node id from search_catalog; paged with offset/next_offset."""
        lineage = await _catalog_doc(ctx, project, "lineage")
        known = lineage.get("parents") or {}
        if node_id not in known:
            raise ToolError(f"node {node_id!r} is not in the lineage of {project!r}; use search_catalog for the full id")
        hops = _impact(lineage, node_id, direction, max(1, min(int(depth), 50)))
        if not include_tests:
            hops = [h for h in hops if not str(h["id"]).startswith(("test.", "unit_test."))]
        out = _window(hops, offset, clamp(limit, 100), "nodes")
        out["by_type"] = {}
        for hop in hops:
            kind = str(hop["id"]).split(".", 1)[0]
            out["by_type"][kind] = out["by_type"].get(kind, 0) + 1
        out["max_distance"] = max((h["distance"] for h in hops), default=0)
        return render(out)

    @server.tool(annotations=READ)
    async def list_catalog_builds(ctx: Context, limit: int = 20) -> str:
        """Recent data-catalog build runs across all projects (status, duration, trigger)."""
        return render(await call_api(ctx, "GET", "/api/f2dc/builds", params={"limit": clamp(limit, 20)}))

    @server.tool(annotations=WRITE)
    async def regenerate_catalog(ctx: Context, name: str) -> str:
        """CHANGES STATE: start rebuilding the data catalog of a project; follow progress with get_catalog_regen_status."""
        return render(await call_api(ctx, "POST", f"/api/f2dc/projects/{_seg(name)}/regenerate"))

    @server.tool(annotations=READ)
    async def get_catalog_regen_status(ctx: Context, name: str) -> str:
        """Progress/state of the data-catalog rebuild for a project."""
        return render(await call_api(ctx, "GET", f"/api/f2dc/projects/{_seg(name)}/regen-status"))

    @server.tool(annotations=WRITE)
    async def scan_catalog_projects(ctx: Context, name: str | None = None) -> str:
        """CHANGES STATE (admin only): re-scan the dbt projects on disk and enrol or update data-catalog projects (one project when `name` is given, otherwise all). The catalog has no schedule: it rebuilds on every CI sync and on demand with regenerate_catalog."""
        path = f"/api/f2dc/projects/{_seg(name)}/scan" if name else "/api/f2dc/scan-all"
        return render(await call_api(ctx, "POST", path))

    @server.tool(annotations=DESTRUCTIVE)
    async def remove_catalog_project(ctx: Context, name: str, purge_reports: bool = True) -> str:
        """CHANGES STATE (admin only): remove a project from the Data Catalog: its build history, its working copy in the control plane and (by default) its generated catalog are deleted. The project stays in the data-model repository; a later CI sync enrols it again."""
        return render(
            await call_api(
                ctx, "DELETE", f"/api/f2dc/projects/{_seg(name)}", params={"purge_reports": purge_reports}
            )
        )

    # ------------------------------------------------------------ streaming

    def _source_body(source_type: str, source: dict[str, Any], username: str, password: str) -> dict[str, Any]:
        return {
            "source_type": source_type,
            "source": source,
            "credentials": {"username": username, "password": password},
        }

    @server.tool(annotations=READ)
    async def get_streaming_options(ctx: Context) -> str:
        """Data streaming (CDC) setup: engine health, supported source types with their fields, the warehouse sink and startup modes. Read this before create_streaming_pipeline."""
        return render(await call_api(ctx, "GET", "/api/streaming/config"))

    @server.tool(annotations=READ)
    async def list_streaming_pipelines(ctx: Context, search: str | None = None, limit: int = 50) -> str:
        """List streaming pipelines with source, sink, desired state and live job status (state, rows read/written, last error)."""
        data = await call_api(ctx, "GET", "/api/streaming/pipelines")
        return render(_filtered(data, search, clamp(limit), "pipelines"))

    @server.tool(annotations=READ)
    async def get_streaming_pipeline(ctx: Context, name: str) -> str:
        """One streaming pipeline: source and sink configuration, job id, live status, row counts and last error. Credentials are never returned."""
        return render(await call_api(ctx, "GET", f"/api/streaming/pipelines/{_seg(name)}"))

    @server.tool(annotations=READ)
    async def test_streaming_connection(
        ctx: Context, source_type: str, source: dict[str, Any], username: str, password: str
    ) -> str:
        """Check that a source database is reachable and ready for change data capture with the given connection fields and credentials; nothing is stored."""
        body = _source_body(source_type, source, username, password)
        return render(await call_api(ctx, "POST", "/api/streaming/test-connection", body=body))

    @server.tool(annotations=READ)
    async def discover_streaming_tables(
        ctx: Context,
        source_type: str,
        source: dict[str, Any],
        username: str,
        password: str,
        search: str | None = None,
        limit: int = 100,
    ) -> str:
        """List the tables of a source database that can be streamed (and why a table is blocked); nothing is stored."""
        body = _source_body(source_type, source, username, password)
        data = await call_api(ctx, "POST", "/api/streaming/discover-tables", body=body)
        return render(_filtered(data, search, clamp(limit, 100), "tables"))

    @server.tool(annotations=WRITE)
    async def create_streaming_pipeline(
        ctx: Context,
        name: str,
        source_type: str,
        source: dict[str, Any],
        username: str,
        password: str,
        sink: dict[str, Any] | None = None,
        description: str | None = None,
        start: bool = True,
    ) -> str:
        """CHANGES STATE: create a streaming (CDC) pipeline from a source database into the platform warehouse and, unless start is false, start it. Source credentials are stored in the platform vault. `source` and `sink` take the fields from get_streaming_options; name is 3-50 lowercase letters, digits or underscores."""
        body = {
            **_source_body(source_type, source, username, password),
            "name": name,
            "description": description,
            "sink": sink or {},
            "start": start,
        }
        return render(await call_api(ctx, "POST", "/api/streaming/pipelines", body=body))

    @server.tool(annotations=WRITE)
    async def start_streaming_pipeline(ctx: Context, name: str) -> str:
        """CHANGES STATE: start a stopped streaming pipeline; it resumes from its last savepoint when one exists."""
        return render(await call_api(ctx, "POST", f"/api/streaming/pipelines/{_seg(name)}/start"))

    @server.tool(annotations=WRITE)
    async def stop_streaming_pipeline(ctx: Context, name: str, force: bool = False) -> str:
        """CHANGES STATE: stop a running streaming pipeline with a savepoint so it can resume later; force skips the savepoint."""
        return render(
            await call_api(ctx, "POST", f"/api/streaming/pipelines/{_seg(name)}/stop", params={"force": force})
        )

    @server.tool(annotations=DESTRUCTIVE)
    async def delete_streaming_pipeline(ctx: Context, name: str) -> str:
        """CHANGES STATE: permanently delete a streaming pipeline: the running job is stopped without a savepoint and the stored source credentials are removed. Data already written to the warehouse stays."""
        return render(await call_api(ctx, "DELETE", f"/api/streaming/pipelines/{_seg(name)}"))

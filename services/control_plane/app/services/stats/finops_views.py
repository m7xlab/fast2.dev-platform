"""Curated BigQuery FinOps views served by ``/api/stats/finops``.

Every view is a fixed SQL template over the monitoring marts
(``bq_audit_warehouse_dataset``: ``fast2dev_bq_*``) or the
dbt_bigquery_monitoring datamarts (``bq_audit_monitoring_dataset``).
Only identifiers from settings and bound query parameters reach BigQuery.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Callable

from app.config import settings

_IDENT = re.compile(r"^[A-Za-z0-9_\-]+$")

FILTER_KEYS = ("range", "date_from", "date_to", "project", "user", "model", "time_zone")
RANGES = {"7d": 7, "30d": 30, "90d": 90}
DEFAULT_RANGE = "30d"


class InvalidFilter(ValueError):
    pass


@dataclass(frozen=True)
class Filters:
    date_from: date
    date_to: date
    project: str | None = None
    user: str | None = None
    model: str | None = None
    time_zone: str | None = None
    range: str | None = None

    def cache_key(self) -> str:
        """Preset ranges key by name, so an entry stays valid every day until the next refresh."""
        period = self.range or f"{self.date_from.isoformat()}..{self.date_to.isoformat()}"
        return "|".join([period] + [getattr(self, k) or "" for k in ("project", "user", "model", "time_zone")])


def parse_filters(raw: dict[str, str | None], *, max_days: int = 400) -> Filters:
    today = date.today()
    preset = (raw.get("range") or "").strip()
    if preset and preset not in RANGES:
        raise InvalidFilter(f"range must be one of {', '.join(RANGES)}")
    if not preset and not (raw.get("date_from") or raw.get("date_to")):
        preset = DEFAULT_RANGE

    def _date(key: str, fallback: date) -> date:
        value = (raw.get(key) or "").strip()
        if not value:
            return fallback
        try:
            return date.fromisoformat(value[:10])
        except ValueError as exc:
            raise InvalidFilter(f"{key} must be YYYY-MM-DD") from exc

    if preset:
        date_to = today
        date_from = today - timedelta(days=RANGES[preset] - 1)
    else:
        date_to = _date("date_to", today)
        date_from = _date("date_from", date_to - timedelta(days=RANGES[DEFAULT_RANGE] - 1))
    if date_from > date_to:
        raise InvalidFilter("date_from is after date_to")
    if (date_to - date_from).days > max_days:
        raise InvalidFilter(f"date range is limited to {max_days} days")

    def _text(key: str) -> str | None:
        value = (raw.get(key) or "").strip()
        if len(value) > 320:
            raise InvalidFilter(f"{key} is too long")
        return value or None

    return Filters(
        date_from=date_from,
        date_to=date_to,
        project=_text("project"),
        user=_text("user"),
        model=_text("model"),
        time_zone=_text("time_zone"),
        range=preset or None,
    )


def _ident(value: str | None, name: str) -> str:
    if not value or not _IDENT.match(value):
        raise RuntimeError(f"{name} is not configured or invalid: {value!r}")
    return value


def marts_ref(table: str) -> str:
    project = _ident(settings.bq_audit_warehouse_project or settings.bq_project_id, "BQ_AUDIT_WAREHOUSE_PROJECT")
    dataset = _ident(settings.bq_audit_warehouse_dataset, "BQ_AUDIT_WAREHOUSE_DATASET")
    return f"`{project}.{dataset}.{table}`"


def package_ref(table: str) -> str:
    project = _ident(settings.bq_audit_warehouse_project or settings.bq_project_id, "BQ_AUDIT_WAREHOUSE_PROJECT")
    dataset = _ident(settings.bq_audit_monitoring_dataset, "BQ_AUDIT_MONITORING_DATASET")
    return f"`{project}.{dataset}.{table}`"


@dataclass
class Query:
    sql: str
    params: list[tuple[str, str, Any]] = field(default_factory=list)


class _Where:
    """Collects WHERE clauses and their bound parameters."""

    def __init__(self) -> None:
        self.clauses: list[str] = []
        self.params: list[tuple[str, str, Any]] = []

    def add(self, clause: str, *params: tuple[str, str, Any]) -> None:
        self.clauses.append(clause)
        self.params.extend(params)

    def sql(self) -> str:
        return ("WHERE " + " AND ".join(self.clauses)) if self.clauses else ""


def _dates(w: _Where, f: Filters, column: str) -> None:
    w.add(
        f"DATE({column}) BETWEEN @date_from AND @date_to",
        ("date_from", "DATE", f.date_from),
        ("date_to", "DATE", f.date_to),
    )


def _eq(w: _Where, column: str, name: str, value: str | None) -> None:
    if value:
        w.add(f"{column} = @{name}", (name, "STRING", value))


def _tz(w: _Where, f: Filters) -> None:
    w.add("time_zone = @time_zone", ("time_zone", "STRING", f.time_zone or settings.bq_audit_report_time_zone))


QUERY_TEXT = "SUBSTR(query, 1, 4000) AS query"


# --------------------------------------------------------------------------- overview


def _spend_daily(f: Filters) -> Query:
    w = _Where()
    if settings.bq_audit_billing_export_enabled:
        _tz(w, f)
        _dates(w, f, "day")
        return Query(
            f"""SELECT day, cost_category, ANY_VALUE(currency) AS currency,
                       SUM(net_cost) AS cost, SUM(cost) AS gross_cost
                FROM {marts_ref('fast2dev_bq_daily_spend')} {w.sql()}
                GROUP BY day, cost_category ORDER BY day, cost_category""",
            w.params,
        )
    _dates(w, f, "day")
    return Query(
        f"""SELECT DATE(day) AS day, cost_category, CAST(NULL AS STRING) AS currency,
                   SUM(cost) AS cost, SUM(cost) AS gross_cost
            FROM {package_ref('daily_spend')} {w.sql()}
            GROUP BY day, cost_category ORDER BY day, cost_category""",
        w.params,
    )


def _cost_trend(f: Filters) -> Query:
    w = _Where()
    _dates(w, f, "day")
    return Query(
        f"""SELECT DATE(day) AS day, SUM(daily_cost) AS daily_cost,
                   SUM(rolling_7d_avg_cost) AS rolling_7d_avg_cost,
                   SUM(rolling_30d_avg_cost) AS rolling_30d_avg_cost
            FROM {package_ref('cost_trend_comparison')} {w.sql()}
            GROUP BY day ORDER BY day""",
        w.params,
    )


def _weekly_spend(f: Filters) -> Query:
    w = _Where()
    _tz(w, f)
    return Query(
        f"""SELECT week_start, week_end, currency, days_with_data, is_complete_week, is_current_week,
                   total_cost, compute_cost, storage_cost, streaming_cost, other_cost,
                   full_week_pace, weekly_limit, change_vs_prev_week_pct, vs_limit_pct, is_over_limit
            FROM {marts_ref('fast2dev_bq_weekly_spend')} {w.sql()}
            ORDER BY week_start DESC LIMIT 26""",
        w.params,
    )


def _project_costs(f: Filters) -> Query:
    w = _Where()
    _eq(w, "project_id", "project", f.project)
    return Query(
        f"""SELECT project_id, compute_cost, storage_monthly_forecast, total_estimated_cost,
                   storage_potential_savings, query_count, unique_users,
                   total_logical_bytes, total_physical_bytes, table_count
            FROM {package_ref('project_cost_summary')} {w.sql()}
            ORDER BY total_estimated_cost DESC LIMIT 100""",
        w.params,
    )


def _recommendations(f: Filters) -> Query:
    w = _Where()
    _eq(w, "project_id", "project", f.project)
    return Query(
        f"""SELECT project_id, recommender_label, subtype, description, priority, priority_rank,
                   impact_category, estimated_monthly_savings, target_resources, last_updated_time
            FROM {package_ref('recommendations')} {w.sql()}
            ORDER BY priority_rank, estimated_monthly_savings DESC LIMIT 200""",
        w.params,
    )


# --------------------------------------------------------------------------- compute


def _compute_daily(f: Filters) -> Query:
    w = _Where()
    _dates(w, f, "day")
    _eq(w, "project_id", "project", f.project)
    return Query(
        f"""SELECT DATE(day) AS day, SUM(total_query_cost) AS query_cost,
                   SUM(total_failing_query_cost) AS failing_query_cost,
                   SUM(query_count) AS query_count, SUM(cache_hits) AS cache_hits,
                   SAFE_DIVIDE(SUM(cache_hits), SUM(query_count)) AS cache_hit_ratio,
                   SUM(total_bytes_billed) AS bytes_billed, SUM(total_slot_ms) / 3600000 AS slot_hours,
                   MAX(unique_users) AS unique_users
            FROM {package_ref('cost_per_project')} {w.sql()}
            GROUP BY day ORDER BY day""",
        w.params,
    )


def _jobs(table: str, order: str) -> Callable[[Filters], Query]:
    def build(f: Filters) -> Query:
        w = _Where()
        _dates(w, f, "hour")
        _eq(w, "project_id", "project", f.project)
        _eq(w, "user_email", "user", f.user)
        return Query(
            f"""SELECT hour, job_id, project_id, user_email, {QUERY_TEXT}, query_cost,
                       total_time_seconds, total_slot_ms, total_bytes_billed, total_bytes_processed,
                       cache_hit, statement_type, priority, error_result.reason AS error_reason
                FROM {package_ref(table)} {w.sql()}
                ORDER BY {order} LIMIT 100""",
            w.params,
        )

    return build


def _repeated_jobs(f: Filters) -> Query:
    return Query(
        f"""SELECT {QUERY_TEXT}, query_count, total_query_cost, cache_hit_ratio, total_slot_ms,
                   ARRAY(SELECT u.value FROM UNNEST(user_emails) u ORDER BY u.sum DESC LIMIT 3) AS top_users
            FROM {package_ref('most_repeated_jobs')}
            ORDER BY total_query_cost DESC LIMIT 100"""
    )


def _materialization_candidates(f: Filters) -> Query:
    return Query(
        f"""SELECT {QUERY_TEXT}, query_count, total_query_cost, avg_query_cost, cache_hit_ratio,
                   potential_savings_from_caching, avg_duration_seconds, total_gb_processed,
                   first_seen, last_seen, materialization_recommendation
            FROM {package_ref('materialization_candidates')}
            ORDER BY potential_savings_from_caching DESC LIMIT 100"""
    )


def _job_failures(f: Filters) -> Query:
    return Query(
        f"""SELECT error_reason, SUBSTR(error_message, 1, 1000) AS error_message, error_count,
                   total_failed_cost, first_occurrence, last_occurrence,
                   ARRAY(SELECT u.value FROM UNNEST(top_affected_users) u ORDER BY u.sum DESC LIMIT 3) AS top_users
            FROM {package_ref('job_failure_analysis')}
            ORDER BY error_count DESC LIMIT 100"""
    )


def _cost_by_label(f: Filters) -> Query:
    w = _Where()
    _dates(w, f, "day")
    _eq(w, "project_id", "project", f.project)
    return Query(
        f"""SELECT label_key, label_value, SUM(total_query_cost) AS query_cost,
                   SUM(query_count) AS query_count, SAFE_DIVIDE(SUM(cache_hits), SUM(query_count)) AS cache_hit_ratio
            FROM {package_ref('cost_by_label')} {w.sql()}
            GROUP BY label_key, label_value ORDER BY query_cost DESC LIMIT 100""",
        w.params,
    )


# --------------------------------------------------------------------------- users


def _user_totals(f: Filters) -> Query:
    w = _Where()
    _tz(w, f)
    _dates(w, f, "day")
    _eq(w, "user_email", "user", f.user)
    return Query(
        f"""SELECT user_email, SUM(query_cost) AS query_cost, SUM(query_count) AS query_count,
                   SUM(tib_processed) AS tib_processed, SUM(slot_hours) AS slot_hours,
                   SAFE_DIVIDE(SUM(query_cost), SUM(query_count)) AS avg_query_cost
            FROM {marts_ref('fast2dev_bq_user_costs_daily')} {w.sql()}
            GROUP BY user_email ORDER BY query_cost DESC LIMIT 200""",
        w.params,
    )


def _user_daily(f: Filters) -> Query:
    w = _Where()
    _tz(w, f)
    _dates(w, f, "day")
    _eq(w, "user_email", "user", f.user)
    return Query(
        f"""SELECT day, user_email, query_cost, query_count
            FROM {marts_ref('fast2dev_bq_user_costs_daily')} {w.sql()}
            ORDER BY day, query_cost DESC""",
        w.params,
    )


# --------------------------------------------------------------------------- dbt


def _model_totals(f: Filters) -> Query:
    w = _Where()
    _tz(w, f)
    _dates(w, f, "day")
    _eq(w, "dbt_model_name", "model", f.model)
    return Query(
        f"""SELECT dbt_project, dbt_model_name, SUM(query_cost) AS query_cost, SUM(run_count) AS run_count,
                   SUM(tib_billed) AS tib_billed,
                   SAFE_DIVIDE(SUM(avg_duration_seconds * run_count), SUM(run_count)) AS avg_duration_seconds,
                   SAFE_DIVIDE(SUM(query_cost), SUM(run_count)) AS cost_per_run
            FROM {marts_ref('fast2dev_bq_model_costs_daily')} {w.sql()}
            GROUP BY dbt_project, dbt_model_name ORDER BY query_cost DESC LIMIT 200""",
        w.params,
    )


def _model_daily(f: Filters) -> Query:
    w = _Where()
    _tz(w, f)
    _dates(w, f, "day")
    _eq(w, "dbt_model_name", "model", f.model)
    return Query(
        f"""SELECT day, dbt_project, dbt_model_name, query_cost, run_count
            FROM {marts_ref('fast2dev_bq_model_costs_daily')} {w.sql()}
            ORDER BY day, query_cost DESC""",
        w.params,
    )


def _model_health(f: Filters) -> Query:
    w = _Where()
    _dates(w, f, "day")
    _eq(w, "dbt_model_name", "model", f.model)
    return Query(
        f"""SELECT dbt_model_name, SUM(query_count) AS runs, SUM(failed_runs) AS failed_runs,
                   SAFE_DIVIDE(SUM(failed_runs), SUM(query_count)) AS failure_rate,
                   MAX(p90_duration_seconds) AS p90_duration_seconds, MAX(max_duration_seconds) AS max_duration_seconds,
                   SAFE_DIVIDE(SUM(cache_hits), SUM(query_count)) AS cache_hit_ratio
            FROM {package_ref('dbt_model_trends')} {w.sql()}
            GROUP BY dbt_model_name ORDER BY failed_runs DESC, max_duration_seconds DESC LIMIT 200""",
        w.params,
    )


# --------------------------------------------------------------------------- storage / savings


def _storage_by_dataset(f: Filters) -> Query:
    w = _Where()
    _eq(w, "project_id", "project", f.project)
    return Query(
        f"""SELECT project_id, dataset_id, logical_gib, physical_gib, logical_cost_monthly_forecast,
                   physical_cost_monthly_forecast, prefer_physical_pricing_model, pricing_model_cost_difference
            FROM {marts_ref('fast2dev_bq_storage_by_dataset')} {w.sql()}
            ORDER BY LEAST(logical_cost_monthly_forecast, physical_cost_monthly_forecast) DESC LIMIT 500""",
        w.params,
    )


_TABLE_COLUMNS = """project_id, dataset_id, table_id, table_type, total_rows, total_logical_bytes,
                   total_physical_bytes, storage_last_modified_time,
                   logical_cost_monthly_forecast, physical_cost_monthly_forecast"""


def _tables(table: str, order: str) -> Callable[[Filters], Query]:
    def build(f: Filters) -> Query:
        w = _Where()
        _eq(w, "project_id", "project", f.project)
        return Query(
            f"SELECT {_TABLE_COLUMNS} FROM {package_ref(table)} {w.sql()} ORDER BY {order} LIMIT 200",
            w.params,
        )

    return build


def _write_only_tables(f: Filters) -> Query:
    w = _Where()
    _eq(w, "project_id", "project", f.project)
    return Query(
        f"""SELECT project_id, dataset_id, table_id, table_type, storage_last_modified_time, last_read_date,
                   days_since_last_write, cost_monthly_forecast, total_logical_bytes, total_rows
            FROM {package_ref('write_only_tables')} {w.sql()}
            ORDER BY cost_monthly_forecast DESC LIMIT 200""",
        w.params,
    )


def _table_savings(f: Filters) -> Query:
    w = _Where()
    _eq(w, "project_id", "project", f.project)
    return Query(
        f"""SELECT project_id, dataset_id, table_id, optimal_storage_billing_model, potential_savings,
                   logical_cost_monthly_forecast, physical_cost_monthly_forecast
            FROM {package_ref('table_with_potential_savings')} {w.sql()}
            ORDER BY potential_savings DESC LIMIT 200""",
        w.params,
    )


def _dataset_savings(f: Filters) -> Query:
    w = _Where()
    _eq(w, "project_id", "project", f.project)
    return Query(
        f"""SELECT project_id, dataset_id, storage_billing_model, optimal_storage_billing_model, potential_savings,
                   logical_cost_monthly_forecast, physical_cost_monthly_forecast
            FROM {package_ref('dataset_with_potential_savings')} {w.sql()}
            ORDER BY potential_savings DESC LIMIT 200""",
        w.params,
    )


@dataclass(frozen=True)
class ViewSpec:
    build: Callable[[Filters], Query]
    tab: str
    requires_billing: bool = False


VIEWS: dict[str, ViewSpec] = {
    "spend_daily": ViewSpec(_spend_daily, "overview"),
    "cost_trend": ViewSpec(_cost_trend, "overview"),
    "weekly_spend": ViewSpec(_weekly_spend, "overview", requires_billing=True),
    "project_costs": ViewSpec(_project_costs, "overview"),
    "compute_daily": ViewSpec(_compute_daily, "compute"),
    "expensive_jobs": ViewSpec(_jobs("most_expensive_jobs", "query_cost DESC"), "compute"),
    "slowest_jobs": ViewSpec(_jobs("slowest_jobs", "total_time_seconds DESC"), "compute"),
    "repeated_jobs": ViewSpec(_repeated_jobs, "compute"),
    "materialization_candidates": ViewSpec(_materialization_candidates, "compute"),
    "job_failures": ViewSpec(_job_failures, "compute"),
    "cost_by_label": ViewSpec(_cost_by_label, "compute"),
    "user_totals": ViewSpec(_user_totals, "users"),
    "user_daily": ViewSpec(_user_daily, "users"),
    "model_totals": ViewSpec(_model_totals, "dbt"),
    "model_daily": ViewSpec(_model_daily, "dbt"),
    "model_health": ViewSpec(_model_health, "dbt"),
    "storage_by_dataset": ViewSpec(_storage_by_dataset, "storage"),
    "expensive_tables": ViewSpec(
        _tables("most_expensive_tables", "LEAST(logical_cost_monthly_forecast, physical_cost_monthly_forecast) DESC"),
        "storage",
    ),
    "unused_tables": ViewSpec(
        _tables("unused_tables", "LEAST(logical_cost_monthly_forecast, physical_cost_monthly_forecast) DESC"),
        "storage",
    ),
    "write_only_tables": ViewSpec(_write_only_tables, "storage"),
    "recommendations": ViewSpec(_recommendations, "savings"),
    "table_savings": ViewSpec(_table_savings, "savings"),
    "dataset_savings": ViewSpec(_dataset_savings, "savings"),
}


def available_views() -> dict[str, ViewSpec]:
    billing = bool(settings.bq_audit_billing_export_enabled)
    return {name: spec for name, spec in VIEWS.items() if billing or not spec.requires_billing}


def build_view(name: str, f: Filters) -> Query:
    spec = available_views().get(name)
    if spec is None:
        raise KeyError(name)
    return spec.build(f)


# --------------------------------------------------------------------------- summary / filters


def summary_queries(f: Filters) -> dict[str, Query]:
    """KPI queries; month-to-date figures are always the current month."""
    tz = _Where()
    _tz(tz, f)
    out: dict[str, Query] = {
        "compute_30d": Query(
            f"""SELECT SUM(total_query_cost) AS query_cost, SUM(query_count) AS query_count,
                       SAFE_DIVIDE(SUM(cache_hits), SUM(query_count)) AS cache_hit_ratio
                FROM {package_ref('cost_per_project')}
                WHERE DATE(day) BETWEEN @date_from AND @date_to""",
            [("date_from", "DATE", f.date_from), ("date_to", "DATE", f.date_to)],
        ),
        "users_30d": Query(
            f"""SELECT COUNT(DISTINCT user_email) AS unique_users
                FROM {marts_ref('fast2dev_bq_user_costs_daily')} {tz.sql()}
                AND day BETWEEN @date_from AND @date_to""",
            tz.params + [("date_from", "DATE", f.date_from), ("date_to", "DATE", f.date_to)],
        ),
        "storage": Query(
            f"""SELECT SUM(LEAST(logical_cost_monthly_forecast, physical_cost_monthly_forecast)) AS storage_monthly_forecast,
                       SUM(logical_gib) AS logical_gib, SUM(physical_gib) AS physical_gib, COUNT(*) AS dataset_count
                FROM {marts_ref('fast2dev_bq_storage_by_dataset')}"""
        ),
        "savings": Query(
            f"""SELECT
                  (SELECT IFNULL(SUM(potential_savings), 0) FROM {package_ref('dataset_with_potential_savings')}) AS storage_savings,
                  (SELECT IFNULL(SUM(estimated_monthly_savings), 0) FROM {package_ref('recommendations')}) AS recommendation_savings,
                  (SELECT COUNT(*) FROM {package_ref('recommendations')}) AS recommendation_count"""
        ),
    }
    if settings.bq_audit_billing_export_enabled:
        out["spend_mtd"] = Query(
            f"""SELECT ANY_VALUE(currency) AS currency, SUM(net_cost) AS spend_mtd,
                       SUM(IF(cost_category = 'compute', net_cost, 0)) AS compute_mtd,
                       SUM(IF(cost_category = 'storage', net_cost, 0)) AS storage_mtd,
                       COUNT(DISTINCT day) AS days_with_data
                FROM {marts_ref('fast2dev_bq_daily_spend')} {tz.sql()}
                AND day >= DATE_TRUNC(CURRENT_DATE(@time_zone), MONTH)""",
            tz.params,
        )
        out["weekly_kpi"] = Query(
            f"""SELECT currency, weekly_limit, current_week_cost, current_week_pace, prev_week_cost,
                       pace_vs_limit_pct, pace_vs_prev_week_pct, alert_status, as_of_date
                FROM {marts_ref('fast2dev_bq_weekly_kpi')} {tz.sql()}""",
            tz.params,
        )
    else:
        out["spend_mtd"] = Query(
            f"""SELECT CAST(NULL AS STRING) AS currency, SUM(cost) AS spend_mtd,
                       SUM(IF(cost_category = 'compute', cost, 0)) AS compute_mtd,
                       SUM(IF(cost_category = 'storage', cost, 0)) AS storage_mtd,
                       COUNT(DISTINCT DATE(day)) AS days_with_data
                FROM {package_ref('daily_spend')}
                WHERE DATE(day) >= DATE_TRUNC(CURRENT_DATE(), MONTH)"""
        )
    return out


def filter_option_queries() -> dict[str, Query]:
    return {
        "projects": Query(
            f"SELECT DISTINCT project_id AS value FROM {package_ref('cost_per_project')} WHERE project_id IS NOT NULL ORDER BY value LIMIT 500"
        ),
        "users": Query(
            f"SELECT DISTINCT user_email AS value FROM {marts_ref('fast2dev_bq_user_costs_daily')} WHERE user_email IS NOT NULL ORDER BY value LIMIT 1000"
        ),
        "models": Query(
            f"SELECT DISTINCT dbt_model_name AS value FROM {marts_ref('fast2dev_bq_model_costs_daily')} ORDER BY value LIMIT 2000"
        ),
        "time_zones": Query(
            f"SELECT DISTINCT time_zone AS value, time_zone_label AS label FROM {marts_ref('fast2dev_bq_user_costs_daily')} ORDER BY value"
        ),
    }

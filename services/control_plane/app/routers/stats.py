"""Warehouse statistics, mounted under ``/api/stats``.

``/finops/*``: BigQuery FinOps, available when the platform warehouse is BigQuery
and FinOps is enabled (``finops_available``). Data comes from the monitoring dbt
marts built by the ``warehouse-stats`` CronJob, which reports each run to
``POST /finops/warm``.

``/motherduck/*``: storage, query activity and dbt run times when the platform
warehouse is MotherDuck (see ``app.services.stats.motherduck``).

Endpoints of the other warehouse answer 404 and the SPA hides them.
"""
from __future__ import annotations

import calendar
import hmac
import logging
from datetime import date, datetime, timezone
from typing import Any

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request, status
from google.cloud import bigquery

from app.config import settings
from app.deps import Principal, require_group
from app.security.rbac_map import DATA_PLATFORM_STATS_GROUP
from app.services.stats import finops_views as fv
from app.services.stats import motherduck as md
from app.services.stats.cache import cached, cache_get, cache_set, invalidate_prefix
from app.services.stats.finops_client import (
    FinopsNotConfigured,
    billing_export_enabled,
    finops_available,
    run_query,
)

logger = logging.getLogger("control_plane.stats")
router = APIRouter(prefix="/api/stats", tags=["stats"])

_PREFIX = "stats:finops:"
_STATUS_KEY = "stats:finops-status"
_STATUS_TTL = 60 * 60 * 24 * 45


def _require_available() -> None:
    if not finops_available():
        raise HTTPException(status_code=404, detail="BigQuery FinOps statistics are not enabled")


def _filters(request: Request) -> fv.Filters:
    try:
        return fv.parse_filters({k: request.query_params.get(k) for k in fv.FILTER_KEYS})
    except fv.InvalidFilter as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _params(query: fv.Query) -> list[bigquery.ScalarQueryParameter]:
    return [bigquery.ScalarQueryParameter(name, typ, value) for name, typ, value in query.params]


async def _run(query: fv.Query) -> list[dict[str, Any]]:
    try:
        return await run_query(query.sql, _params(query))
    except FinopsNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.warning("finops query failed: %s", str(exc)[:500])
        raise HTTPException(status_code=502, detail="BigQuery query failed; the monitoring job may not have run yet") from exc


async def _summary(f: fv.Filters) -> dict[str, Any]:
    queries = fv.summary_queries(f)
    rows: dict[str, dict[str, Any]] = {}
    for key, q in queries.items():
        try:
            result = await run_query(q.sql, _params(q))
            rows[key] = result[0] if result else {}
        except Exception as exc:  # noqa: BLE001
            logger.warning("finops summary %s failed: %s", key, str(exc)[:300])
            rows[key] = {}
    spend = rows.get("spend_mtd", {})
    today = date.today()
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    spend_mtd = spend.get("spend_mtd")
    forecast = spend_mtd / today.day * days_in_month if spend_mtd is not None and today.day else None
    savings = rows.get("savings", {})
    potential = (savings.get("storage_savings") or 0) + (savings.get("recommendation_savings") or 0)
    return {
        "mode": "invoiced" if billing_export_enabled() else "estimated",
        "currency": spend.get("currency"),
        "spend_mtd": spend_mtd,
        "compute_mtd": spend.get("compute_mtd"),
        "storage_mtd": spend.get("storage_mtd"),
        "month_forecast": forecast,
        "weekly": rows.get("weekly_kpi") or None,
        "query_cost_period": rows.get("compute_30d", {}).get("query_cost"),
        "query_count_period": rows.get("compute_30d", {}).get("query_count"),
        "cache_hit_ratio": rows.get("compute_30d", {}).get("cache_hit_ratio"),
        "unique_users_period": rows.get("users_30d", {}).get("unique_users"),
        "storage_monthly_forecast": rows.get("storage", {}).get("storage_monthly_forecast"),
        "logical_gib": rows.get("storage", {}).get("logical_gib"),
        "physical_gib": rows.get("storage", {}).get("physical_gib"),
        "dataset_count": rows.get("storage", {}).get("dataset_count"),
        "potential_savings": potential,
        "recommendation_count": savings.get("recommendation_count"),
        "date_from": f.date_from.isoformat(),
        "date_to": f.date_to.isoformat(),
        "time_zone": f.time_zone or settings.bq_audit_report_time_zone,
    }


async def _filter_options() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, q in fv.filter_option_queries().items():
        try:
            out[key] = await run_query(q.sql)
        except Exception as exc:  # noqa: BLE001
            logger.warning("finops filter %s failed: %s", key, str(exc)[:300])
            out[key] = []
    out["projects"] = [r["value"] for r in out["projects"]]
    out["users"] = [r["value"] for r in out["users"]]
    out["models"] = [r["value"] for r in out["models"]]
    return out


@router.get("/platform")
async def platform_stats(
    source: str | None = None,
    _p: Principal = Depends(require_group(DATA_PLATFORM_STATS_GROUP)),
) -> dict[str, Any]:
    """Latest platform metrics snapshot (the numbers behind the landing page tiles)."""
    from app.services import platform_metrics as pm

    if source is not None and source not in pm.SOURCES:
        raise HTTPException(status_code=404, detail=f"unknown source {source!r}; use one of {sorted(pm.SOURCES)}")
    out: dict[str, Any] = {"refresh_seconds": pm.REFRESH_SECONDS, "sources": {}}
    for name in pm.SOURCES:
        if source is not None and name != source:
            continue
        health = pm._health.get(name) or {}
        metrics = [
            {
                "metric": metric,
                "help": help_text,
                "series": [{**dict(zip(labels, values)), "value": value} for values, value in series],
            }
            for metric, help_text, labels, series in pm._snapshot.get(name, [])
        ]
        out["sources"][name] = {
            "up": bool(health.get("up")),
            "last_success": (
                datetime.fromtimestamp(health["last_success"], tz=timezone.utc).isoformat()
                if health.get("last_success") else None
            ),
            "metrics": metrics,
        }
    return out


@router.get("/finops/config")
async def finops_config(principal: Principal = Depends(require_group(DATA_PLATFORM_STATS_GROUP))) -> dict[str, Any]:
    _require_available()
    run = await cache_get(_STATUS_KEY)
    if run and not principal.is_admin:
        run = {k: v for k, v in run.items() if k != "problems"}
    return {
        "mode": "invoiced" if billing_export_enabled() else "estimated",
        "billing_export_enabled": billing_export_enabled(),
        "report_time_zone": settings.bq_audit_report_time_zone,
        "views": {name: spec.tab for name, spec in fv.available_views().items()},
        "last_run": run,
    }


@router.get("/finops/summary")
async def finops_summary(
    request: Request,
    _p: Principal = Depends(require_group(DATA_PLATFORM_STATS_GROUP)),
) -> dict[str, Any]:
    _require_available()
    f = _filters(request)
    return await cached(f"{_PREFIX}summary:{f.cache_key()}", ttl=settings.bq_audit_cache_ttl, producer=lambda: _summary(f))


@router.get("/finops/filters")
async def finops_filters(_p: Principal = Depends(require_group(DATA_PLATFORM_STATS_GROUP))) -> dict[str, Any]:
    _require_available()
    return await cached(f"{_PREFIX}filters", ttl=settings.bq_audit_cache_ttl, producer=_filter_options)


@router.get("/finops/views/{name}")
async def finops_view(
    name: str,
    request: Request,
    _p: Principal = Depends(require_group(DATA_PLATFORM_STATS_GROUP)),
) -> dict[str, Any]:
    _require_available()
    f = _filters(request)
    try:
        query = fv.build_view(name, f)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown view {name!r}") from exc

    async def produce() -> dict[str, Any]:
        rows = await _run(query)
        return {"view": name, "rows": rows, "count": len(rows)}

    return await cached(f"{_PREFIX}view:{name}:{f.cache_key()}", ttl=settings.bq_audit_cache_ttl, producer=produce)


@router.post("/finops/warm")
async def finops_warm(
    payload: dict[str, Any] = Body(default_factory=dict),
    x_warm_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Run report from the warehouse-stats CronJob (X-Warm-Token, not OIDC)."""
    expected = settings.bq_audit_warm_token.get_secret_value() if settings.bq_audit_warm_token else ""
    if not expected or not x_warm_token or not hmac.compare_digest(x_warm_token, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid warm token")
    _require_available()
    run_status = "ok" if payload.get("status") == "ok" else "failed"
    problems = [str(p)[:500] for p in (payload.get("problems") or [])][:20]
    await cache_set(
        _STATUS_KEY,
        {
            "status": run_status,
            "problems": problems,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "duration_seconds": payload.get("duration_seconds"),
        },
        ttl=_STATUS_TTL,
    )
    warmed, failed = 0, []
    if run_status == "ok":
        await invalidate_prefix(_PREFIX)
        jobs: list[tuple[str, Any]] = [(f"{_PREFIX}filters", _filter_options)]
        for preset in fv.RANGES:
            f = fv.parse_filters({"range": preset})
            jobs.append((f"{_PREFIX}summary:{f.cache_key()}", lambda f=f: _summary(f)))
            for name in fv.available_views():
                q = fv.build_view(name, f)

                async def produce(q=q, name=name) -> dict[str, Any]:
                    rows = await run_query(q.sql, _params(q))
                    return {"view": name, "rows": rows, "count": len(rows)}

                jobs.append((f"{_PREFIX}view:{name}:{f.cache_key()}", produce))
        for key, producer in jobs:
            try:
                await cache_set(key, await producer(), ttl=settings.bq_audit_cache_ttl)
                warmed += 1
            except Exception as exc:  # noqa: BLE001
                failed.append(key.removeprefix(_PREFIX))
                logger.warning("finops warm %s failed: %s", key, str(exc)[:300])
    logger.info("finops run reported %s, warmed=%s failed=%s", run_status, warmed, len(failed))
    return {"status": run_status, "warmed": warmed, "failed": failed}


# MotherDuck ---------------------------------------------------------------

_MD_PREFIX = "stats:motherduck:"
_MD_TTL = 60 * 60


def _require_motherduck() -> None:
    if not md.motherduck_stats_available():
        raise HTTPException(status_code=404, detail="MotherDuck statistics are not enabled")


async def _md_query(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    try:
        return await md.run_query(sql, params)
    except md.MotherduckNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except md.QueryHistoryUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("motherduck stats query failed: %s", str(exc)[:500])
        raise HTTPException(status_code=502, detail="MotherDuck query failed") from exc


@router.get("/motherduck/config")
async def motherduck_config(_p: Principal = Depends(require_group(DATA_PLATFORM_STATS_GROUP))) -> dict[str, Any]:
    _require_motherduck()

    async def produce() -> dict[str, Any]:
        try:
            return {"query_history": await md.query_history_available()}
        except Exception as exc:  # noqa: BLE001
            logger.warning("motherduck query history probe failed: %s", str(exc)[:300])
            return {"query_history": False}

    probe = await cached(f"{_MD_PREFIX}probe", ttl=6 * _MD_TTL, producer=produce)
    return {
        "warehouse": "motherduck",
        "database": settings.motherduck_database,
        "query_history": probe["query_history"],
        "max_days": md.MAX_DAYS,
    }


@router.get("/motherduck/storage")
async def motherduck_storage(_p: Principal = Depends(require_group(DATA_PLATFORM_STATS_GROUP))) -> dict[str, Any]:
    _require_motherduck()

    async def produce() -> dict[str, Any]:
        rows = await _md_query(md.STORAGE_SQL)
        return {"rows": rows, "count": len(rows)}

    return await cached(f"{_MD_PREFIX}storage", ttl=_MD_TTL, producer=produce)


@router.get("/motherduck/storage_trend")
async def motherduck_storage_trend(
    days: int | None = None,
    _p: Principal = Depends(require_group(DATA_PLATFORM_STATS_GROUP)),
) -> dict[str, Any]:
    _require_motherduck()
    n = md.clamp_days(days)

    async def produce() -> dict[str, Any]:
        rows = await _md_query(md.STORAGE_TREND_SQL, [n])
        return {"days": n, "rows": rows, "count": len(rows)}

    return await cached(f"{_MD_PREFIX}storage_trend:{n}", ttl=_MD_TTL, producer=produce)


@router.get("/motherduck/queries")
async def motherduck_queries(
    days: int | None = None,
    _p: Principal = Depends(require_group(DATA_PLATFORM_STATS_GROUP)),
) -> dict[str, Any]:
    _require_motherduck()
    n = md.clamp_days(days)

    async def produce() -> dict[str, Any]:
        try:
            return {
                "available": True,
                "days": n,
                "daily": await _md_query(md.QUERIES_DAILY_SQL, [n]),
                "users": await _md_query(md.QUERIES_USERS_SQL, [n]),
                "slowest": await _md_query(md.QUERIES_SLOWEST_SQL, [n]),
            }
        except md.QueryHistoryUnavailable:
            return {"available": False, "days": n, "reason": "Query history needs the MotherDuck Business plan."}

    return await cached(f"{_MD_PREFIX}queries:{n}", ttl=_MD_TTL, producer=produce)


@router.get("/motherduck/dbt")
async def motherduck_dbt(
    days: int | None = None,
    _p: Principal = Depends(require_group(DATA_PLATFORM_STATS_GROUP)),
) -> dict[str, Any]:
    _require_motherduck()
    n = md.clamp_days(days)
    rows = await md.dbt_runs(n)
    return {"days": n, "rows": rows, "count": len(rows)}

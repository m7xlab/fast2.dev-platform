"""FastAPI application factory for the fast2dev Control Plane.

Startup order (matches §1 "must not boot without Keycloak + DB"):
  1. Settings() is constructed on first import -> ValidationError if any required var is missing.
  2. lifespan() ensures schema, optionally runs Alembic, starts APScheduler, mounts routers.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.middleware.origin_check import OriginCheckMiddleware
from app.config import settings
from app.db import ensure_schema, SessionLocal
# JSON structured logs to stdout + OTLP/HTTP export +
# per-request access logs. ``configure_logging`` is called once before
# any other module imports a logger so the structlog processor chain
# is in place when FastAPI / uvicorn / SQLAlchemy emit their first
# line.
from app.logging_ import (
    AccessLogMiddleware,
    RequestIDMiddleware,
    configure_logging,
)
from app.middleware.audit import AuditMiddleware
from app.routers.auth import router as auth_router
from app.routers.catalog import routes_to_mount as catalog_legacy_routes  # /api/catalog/* alias
from app.routers.f2dc import router as f2dc_router        # canonical /api/f2dc/*
from app.routers.configuration import router as configuration_router
from app.routers.admin import router as admin_router
from app.routers.nav import router as nav_router
from app.routers.dbt_init import router as dbt_init_router
from app.routers.dbt_manage import router as dbt_manage_router
from app.routers.ci import router as ci_router
from app.routers.health import router as health_router
from app.routers.home import router as home_router
from app.routers.iframes import router as iframes_router
from app.routers.theme_bridge import router as theme_bridge_router
from app.routers.sessions import router as sessions_router
from app.routers.profile import router as profile_router
from app.routers.quality import routes_to_mount as quality_legacy_routes  # /api/quality/* alias
from app.routers.f2dq_notifications import router as f2dq_notifications_router
from app.routers.f2dq import router as f2dq_router        # canonical /api/f2dq/*
from app.routers.stats import router as stats_router
from app.routers.streaming import router as streaming_router
# Administrator Panel + module toggles + custom iframes
from app.routers.modules import router as modules_router
from app.routers.iframe_sites import router as iframe_sites_router
from app.routers.external_links import router as external_links_router
from app.routers.insights import router as insights_router
from app.routers.nav_sections import router as nav_sections_router
# Vault reverse-proxy so the Admin Panel's /admin/vault tab can
# embed the in-cluster Vault UI as a same-origin iframe. Mounted last
# so /api/iframes/* + /api/admin/* take precedence on any path-prefix
# conflicts (there shouldn't be any, but ordering matches the rest of
# the file).
from app.routers.vault_proxy import router as vault_proxy_router
# Profile avatar upload + serve. Multipart POST
# /api/profile/avatar + GET /api/profile/avatar/{user_id} for serving
# the resulting PNG. Self-only delete.
from app.routers.avatar import router as avatar_router
# Admin → Appearance — custom logos. Public GET /api/branding[/logo/{slot}]
# (the login page renders pre-auth), admin-only upload / delete.
from app.routers.branding import router as branding_router
from app.routers.pr_templates import router as pr_templates_router
# dbt-projects console (themed aggregate page that surfaces
# f2dc + f2dq health for a single dbt project). Mounted at ``/dbt/*``
# (HTML, not under /api).
from app.routers.dbt_projects import router as dbt_projects_router
# Pre-built static sites baked into the CP image at build
# time. Served at ``/f2dc/built/<n>/...`` and ``/f2dq/built/<n>/...``
# so the iframe surfaces stop 404'ing on a fresh install when the
# upstream dbdocs / f2dq subprocesses are unavailable.
from app.routers.sites_built import f2dc_router as sites_built_f2dc_router
from app.routers.sites_built import f2dq_router as sites_built_f2dq_router
# JSON aggregate GET /api/dbt/projects/{name} that mirrors the
# HTML dbt-projects console. Mounted BEFORE the dbt-engine router so
# the GET on /projects/{name} wins on the same prefix — the engine
# only owns /projects/{name}/compile, /compile-status, /cache/invalidate.
from app.routers.dbt_project_summary import router as dbt_project_summary_router
# Single per-project dbt compile action shared by f2dc, f2dq,
# and the dbt-projects console. Mounted at ``/api/dbt/*`` so the SPA
# can deep-link the compile button there.
from app.routers.dbt_engine import router as dbt_engine_router

logger = logging.getLogger("control_plane")
# Switch the process to JSON structured logs. ``configure_logging``
# installs the structlog processor chain (stdout JSON) AND bridges stdlib
# ``logging`` (uvicorn / sqlalchemy / alembic) into the same JSON
# formatter so EVERY line on stdout is a JSON object.
configure_logging(level=settings.log_level)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # The ``control_plane`` stdlib logger now goes through the
    # JSON formatter (see configure_logging), so the structured fields
    # below are emitted as a JSON object on stdout.
    logger.info(
        "control-plane booting env=%s customer=%s",
        settings.app_env,
        settings.customer,
    )

    # Every subsystem init is recorded on
    # ``app.state.subsystem_health``. A failure DOES NOT crash the
    # process (so the operator can still hit ``/api`` for diagnostics)
    # but it DOES set ``app.state.ready = False``, which the ``/ready``
    # endpoint turns into a 503 + which the k8s readiness probe turns
    # into ``pod 0/1 → removed from Service endpoints``.
    app.state.subsystem_health = {}
    app.state.ready = False

    def _record(subsystem: str, exc: BaseException) -> None:
        """Log the failure clearly and pin it on ``app.state``."""
        msg = f"{type(exc).__name__}: {exc}"
        app.state.subsystem_health[subsystem] = msg
        logger.error("lifespan: %s FAILED — %s", subsystem, msg)

    # Schema bootstrap + alembic migrations are skipped in development unless
    # ``RUN_MIGRATIONS_ON_STARTUP=true`` is explicit. This lets you ``uvicorn
    # app.main:app --reload`` without a live Postgres at localhost.
    if settings.run_migrations_on_startup:
        try:
            await ensure_schema()
            from alembic import command
            from alembic.config import Config as AlembicConfig

            cfg = AlembicConfig(str(Path(__file__).resolve().parent.parent / "alembic.ini"))
            await run_async(lambda: command.upgrade(cfg, "head"))
            # alembic's env.py calls ``logging.fileConfig`` which swaps
            # the root handler for alembic.ini's plain console one (see
            # ``alembic/env.py``). Re-install the JSON chain so every
            # post-migration boot line keeps its timestamp + structure.
            configure_logging(level=settings.log_level)
            logger.info("alembic upgrade head complete")
            app.state.subsystem_health["alembic"] = "ok"
        except Exception as exc:  # noqa: BLE001
            _record("alembic", exc)
            raise  # migrations are non-negotiable — fail the boot
    else:
        logger.info("RUN_MIGRATIONS_ON_STARTUP=false — skipping schema bootstrap")
        app.state.subsystem_health["alembic"] = "skipped"

    # dbt Project Management Phase 2 — staged config drafts persist in
    # ``control_plane.dbt_drafts`` (survive pod restarts). The store
    # degrades to memory-only if the DB is unavailable.
    try:
        from app.services.dbt_mgmt import drafts as drafts_store
        from app.services.dbt_mgmt.drafts_db import DbPersistence

        drafts_store.set_persistence(DbPersistence())
        logger.info("dbt draft persistence: dbt_drafts")
        app.state.subsystem_health["dbt_drafts"] = "ok"
    except Exception as exc:  # noqa: BLE001
        _record("dbt_drafts", exc)

    try:
        from app.services.scheduler import start_scheduler

        start_scheduler()
        logger.info("apscheduler started")
        app.state.subsystem_health["apscheduler"] = "ok"
    except ModuleNotFoundError:
        logger.info("apscheduler not yet wired; skipping")
        app.state.subsystem_health["apscheduler"] = "skipped"
    except Exception as exc:  # noqa: BLE001
        _record("apscheduler", exc)

    # F2DQ (fast2.dev Data Quality) bootstrap. Make sure
    # /data/{projects,reports} exist (or are mountable), sync the
    # registry with the filesystem, then install one APScheduler cron
    # job per enabled project.
    try:
        from app.services.quality.registry import get_registry
        from app.services.quality.scheduler import install_cron_jobs

        registry = get_registry()
        registry.ensure_root_directories()
        diff = await registry.sync_with_filesystem()
        logger.info("f2dq registry sync on boot: %s", diff)
        # ALWAYS reconcile the cron jobs with the (possibly unchanged)
        # registry on boot — the enabled/schedule_enabled flags are the
        # source of truth, so a schedule the operator disabled must not
        # come back from a stale APScheduler jobstore entry.
        sched = await install_cron_jobs()
        logger.info("f2dq cron jobs on boot: %s", sched)
        app.state.subsystem_health["f2dq"] = "ok"
    except Exception as exc:  # noqa: BLE001
        _record("f2dq", exc)

    # F2DC (fast2.dev Data Catalog) bootstrap. Same shape as the
    # f2dq block above: ensure the projects root exists, sync the
    # registry with the filesystem. ``target/site/`` is created lazily by
    # the runner on first build (no startup walk), so this block is cheap.
    # f2dc has NO schedule anymore (the catalog refreshes on every CI
    # sync + manual "Run now") — we only purge ``f2dc-regen:*`` jobs that
    # older releases left in the Postgres jobstore.
    try:
        from app.services.catalog.registry import get_registry as get_catalog_registry
        from app.services.catalog.scheduler import purge_cron_jobs as purge_catalog_cron_jobs

        catalog_registry = get_catalog_registry()
        catalog_registry.ensure_root_directories()
        catalog_diff = await catalog_registry.sync_with_filesystem()
        logger.info("f2dc registry sync on boot: %s", catalog_diff)
        catalog_sched = purge_catalog_cron_jobs()
        logger.info("f2dc cron jobs purged on boot: %s", catalog_sched)
        app.state.subsystem_health["f2dc"] = "ok"
    except Exception as exc:  # noqa: BLE001
        _record("f2dc", exc)

    # Readiness gate. ``/ready`` returns 503 when any
    # subsystem that we expect to be live in prod reported a failure.
    # We exclude ``apscheduler=skipped`` (dev-only) and tolerate
    # ``alembic=skipped`` (dev-only) — they're not failures.
    def _expected_ok(name: str) -> bool:
        status = app.state.subsystem_health.get(name)
        return status in (None, "ok", "skipped")

    if all(_expected_ok(n) for n in ("apscheduler", "f2dq", "f2dc")):
        app.state.ready = True
        logger.info("control-plane ready: all subsystems healthy")
    else:
        failed = [
            k for k, v in app.state.subsystem_health.items()
            if v not in (None, "ok", "skipped")
        ]
        logger.error(
            "control-plane DEGRADED — failing /ready: %s",
            ", ".join(failed),
        )

    # ---- Background metrics refresh (post-boot, non-blocking) ----------
    # The reconciliation above is cheap FS work only (enumerate
    # /data/projects, upsert rows, tombstone/purge removed dirs) so the
    # API serves within seconds of pod start at 500+ projects. The
    # expensive per-project metrics (manifest.json parses, site-dir size
    # walks, f2dq report JSON reads) run here AFTER the app is    # serving, via ``asyncio.to_thread`` inside each registry. Until    # this finishes the list/detail endpoints serve the stored DB    # columns (briefly stale / zero on a fresh install — by design).
    # create_task() schedules the coroutine on the running loop without
    # awaiting it, so startup returns immediately.
    app.state.metrics_refresh_task = asyncio.create_task(
        background_metrics_refresh()
    )

    app.state.platform_metrics_task = None
    if settings.platform_metrics_port:
        try:
            from app.services import platform_metrics

            app.state.platform_metrics_task = platform_metrics.start(settings.platform_metrics_port)
            app.state.subsystem_health["platform_metrics"] = "ok"
        except Exception as exc:  # noqa: BLE001
            logger.warning("platform metrics exporter not started: %s", exc)
            app.state.subsystem_health["platform_metrics"] = "skipped"

    app.state.home_tiles_task = None
    try:
        from app.services.home import service as home_tiles

        app.state.home_tiles_task = home_tiles.start()
        app.state.subsystem_health["home_tiles"] = "ok"
    except Exception as exc:  # noqa: BLE001
        logger.warning("home tile refresher not started: %s", exc)
        app.state.subsystem_health["home_tiles"] = "skipped"

    from app.mcp import mcp_lifespan

    mcp_stack = AsyncExitStack()
    try:
        await mcp_stack.enter_async_context(mcp_lifespan(app))
        app.state.subsystem_health["mcp"] = "ok" if app.state.mcp_asgi is not None else "skipped"
    except Exception as exc:  # noqa: BLE001
        app.state.mcp_asgi = None
        _record("mcp", exc)

    yield

    try:
        await mcp_stack.aclose()
    except Exception:  # noqa: BLE001
        pass

    _ht_task = getattr(app.state, "home_tiles_task", None)
    if _ht_task is not None:
        _ht_task.cancel()

    _pm_task = getattr(app.state, "platform_metrics_task", None)
    if _pm_task is not None:
        _pm_task.cancel()

    _task = getattr(app.state, "metrics_refresh_task", None)
    if _task is not None:
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            pass

    try:
        from app.services.scheduler import shutdown_scheduler

        shutdown_scheduler()
    except Exception:  # noqa: BLE001
        pass
    try:
        # Cancel any in-flight regenerations so we don't leak
        # child processes after the pod is asked to stop.
        from app.services.quality.runner import get_runner

        get_runner().shutdown(wait=False)
    except Exception:  # noqa: BLE001
        pass
    try:
        # Same shutdown hook for the f2dc catalog runner.
        from app.services.catalog.runner import get_runner as get_catalog_runner

        get_catalog_runner().shutdown(wait=False)
    except Exception:  # noqa: BLE001
        pass
    try:
        await SessionLocal().close()
    except Exception:  # noqa: BLE001
        pass


async def background_metrics_refresh() -> None:
    """Post-boot per-project metrics refresh (never blocks startup).

    Fills the metric DB columns the f2dc / f2dq list+detail endpoints
    serve: model / column counts from ``manifest.json``, site size, ERD
    flag (f2dc) and alert / drift / test counts from the f2dq summary
    reports (f2dq). The heavy FS reads run on a worker thread
    (``asyncio.to_thread`` inside each registry's ``refresh_all_metrics``).

    Start / completion + duration are logged. A failure is logged and
    left for the next boot's refresh — it must NEVER crash the app; the
    API keeps serving whatever metrics are already stored (briefly
    stale / zero on a fresh install).
    """
    import time

    started = time.monotonic()
    logger.info("background metrics refresh: starting")
    try:
        from app.services.catalog.registry import (
            get_registry as get_catalog_registry,
        )
        from app.services.quality.registry import (
            get_registry as get_quality_registry,
        )

        f2dq = await get_quality_registry().refresh_all_metrics()
        f2dc = await get_catalog_registry().refresh_all_metrics()
        logger.info(
            "background metrics refresh: complete in %.2fs (f2dq=%s f2dc=%s)",
            time.monotonic() - started,
            f2dq,
            f2dc,
        )
    except Exception:  # noqa: BLE001
        logger.exception(
            "background metrics refresh: FAILED after %.2fs — metrics stay "
            "stale until the next boot",
            time.monotonic() - started,
        )


async def run_async(fn):
    """Run a sync callable to completion on a worker thread.

    We deliberately avoid ``asyncio.get_event_loop()`` here because, during
    ``lifespan()``, the FastAPI event loop is not yet running and ``run_in_executor``
    would block forever waiting for it. Using ``asyncio.to_thread`` schedules the
    work without binding to the current (non-running) loop.
    """
    import asyncio

    return await asyncio.to_thread(fn)


def _session_secret() -> str:
    """Stable per-deploy session signing key.

    Falls back to a derived key in dev so a missing secret doesn't crash startup,
    but in any other env we require it via env var (set by the Helm chart).
    """
    import hashlib
    import os

    raw = os.getenv("SESSION_SECRET") or os.getenv("CPL_SESSION_SECRET")
    if raw:
        return raw
    if settings.app_env == "development":
        return hashlib.sha256(f"dev-{settings.db_name}".encode()).hexdigest()
    raise RuntimeError(
        "SESSION_SECRET env var is required outside of development "
        "(set it via Helm values → control_plane.env.SESSION_SECRET)."
    )


def _resolve_cors_origins() -> list[str]:
    """CORS lockdown.

    Production (``APP_ENV=production``) returns ``settings.cors_allowed_origins``
    verbatim — the default is ``["https://data.fast2.dev"]`` only, no
    localhost entries ever ship to prod.

    Non-production envs append the two localhost SPA dev origins so a
    developer can keep using ``http://localhost:5173`` (vite) or
    ``http://localhost:8080`` (nginx) for hot reload. ``public_base_url``
    is always included for back-compat (operators sometimes set it to a
    vanity host like ``https://console.data.fast2.dev``).
    """
    origins = list(settings.cors_allowed_origins)
    if settings.public_base_url and settings.public_base_url not in origins:
        origins.append(settings.public_base_url)
    if settings.app_env != "production":
        for dev_origin in ("http://localhost:5173", "http://localhost:8080"):
            if dev_origin not in origins:
                origins.append(dev_origin)
    return origins


def create_app() -> FastAPI:
    app = FastAPI(
        title="fast2dev Control Plane",
        description="Unified control plane for the fast2.dev data platform.",
        version="0.1.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        # ``settings.cors_allowed_origins`` ships with the
        # single production origin (``https://data.fast2.dev``). Local
        # dev origins are appended ONLY when ``APP_ENV != "production"``
        # so they never reach a prod build. ``public_base_url`` is
        # included for back-compat with operators that set it to a
        # vanity host.
        allow_origins=_resolve_cors_origins(),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-Requested-With",
            "Accept",
        ],
    )

    # PKCE flow stores state + code_verifier in the session.
    # Starlette's built-in signed-cookie SessionMiddleware handles the
    # round-trip state cookie. A separate Redis-backed store
    # (``app.services.session_store.RedisSessionStore``) is exposed via
    # the /api/session router so we can verify the store survives pod
    # restarts.
    app.add_middleware(
        SessionMiddleware,
        secret_key=_session_secret(),
        https_only=settings.app_env != "development",
        same_site="lax",
        max_age=1800,
    )
    # Access log FIRST (innermost), then RequestIDMiddleware
    # OUTSIDE so the access log line already has ``request_id`` set.
    # Starlette runs middleware in reverse-registration order on the
    # request, so the LAST one registered runs FIRST on the request.
    app.add_middleware(OriginCheckMiddleware)
    app.add_middleware(RequestIDMiddleware)
    app.add_middleware(AccessLogMiddleware)
    app.add_middleware(AuditMiddleware)

    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(profile_router)
    app.include_router(configuration_router)
    app.include_router(admin_router)
    app.include_router(nav_router)
    app.include_router(home_router)
    app.include_router(dbt_init_router)
    app.include_router(dbt_manage_router)
    app.include_router(ci_router)
    app.include_router(stats_router)
    app.include_router(streaming_router)
    # f2dc: mount BOTH the canonical f2dc router
    # (preferred — new endpoints under /api/f2dc/*) and the legacy
    # /api/catalog/* alias (back-compat — the previous Stage-8 in-memory
    # ingest surface that the old DataCatalog.tsx SPA used). We can't just
    # ``include_router(catalog_router)`` because the canonical f2dc routes
    # already have their ``/api/f2dc`` prefix baked into each
    # ``APIRoute.path`` — nesting them under a ``prefix=/api/catalog``
    # sub-router would produce ``/api/catalog/api/f2dc/...``. Instead we
    # expose ``routes_to_mount`` from ``app.routers.catalog`` — a flat list
    # of APIRoute objects with the prefix rewritten to ``/api/catalog``
    # — and call ``app.add_api_route`` for each one. This mirrors the
    # quality/f2dq alias pattern.
    app.include_router(f2dc_router)
    for _route in catalog_legacy_routes:
        app.add_api_route(
            path=_route.path,
            endpoint=_route.endpoint,
            methods=list(_route.methods or []),
            tags=_route.tags,
            summary=_route.summary,
            description=_route.description,
            response_description=_route.response_description,
            deprecated=_route.deprecated,
            include_in_schema=_route.include_in_schema,
            name=_route.name,
            operation_id=_route.operation_id,
        )
    # f2dq: mount BOTH the canonical f2dq router
    # (preferred) and a legacy /api/quality/* alias (back-compat for
    # the original /api/quality surface). We can't just
    # ``include_router(quality_router)`` because the canonical f2dq
    # routes already have their ``/api/f2dq`` prefix baked into each
    # ``APIRoute.path`` — nesting them under a ``prefix=/api/quality``
    # sub-router would produce ``/api/quality/api/f2dq/...``. Instead
    # we expose ``routes_to_mount`` from ``app.routers.quality`` —
    # a flat list of APIRoute objects with the prefix rewritten to
    # ``/api/quality`` — and call ``app.add_api_route`` for each one.
    app.include_router(f2dq_notifications_router)
    app.include_router(f2dq_router)
    for _route in quality_legacy_routes:
        app.add_api_route(
            path=_route.path,
            endpoint=_route.endpoint,
            methods=list(_route.methods or []),
            tags=_route.tags,
            summary=_route.summary,
            description=_route.description,
            response_description=_route.response_description,
            deprecated=_route.deprecated,
            include_in_schema=_route.include_in_schema,
            name=_route.name,
            operation_id=_route.operation_id,
            response_model=_route.response_model,
            status_code=_route.status_code,
        )
    app.include_router(iframes_router)
    app.include_router(theme_bridge_router)
    app.include_router(sessions_router)
    # Administrator Panel: module enable/disable + custom iframe
    # configurator (auth-guarded per-route via ``require_admin``). Mounted
    # last so all the canonical admin / user routers take precedence on
    # any path-prefix conflicts (there shouldn't be any, but ordering
    # matches the rest of the file).
    app.include_router(modules_router)
    app.include_router(iframe_sites_router)
    app.include_router(external_links_router)
    app.include_router(insights_router)
    app.include_router(nav_sections_router)
    # Vault reverse-proxy (admin-only). Sits at /api/vault-proxy/*
    # so the Admin Panel's /admin/vault tab can render the in-cluster
    # Vault UI as a same-origin iframe.
    app.include_router(vault_proxy_router)
    # Profile avatar upload + serve. Mounted before the SPA
    # catch-all so /api/profile/avatar never gets shadowed by the
    # SPA's index.html fallback.
    app.include_router(avatar_router)
    app.include_router(branding_router)
    app.include_router(pr_templates_router)
    # Themed dbt-projects console. Plain HTML, not under
    # ``/api``; mounted before the SPA static-file fallback so requests
    # for ``/dbt/projects/<name>`` never get shadowed by index.html.
    app.include_router(dbt_projects_router)
    # Pre-built static-site routers. Served from the bundled
    # ``/app/static/sites_built/`` tree so /f2dc/built/<n>/ and
    # /f2dq/built/<n>/ stop 404'ing on a fresh install when the
    # upstream dbdocs / f2dq subprocesses can't run.
    app.include_router(sites_built_f2dc_router)
    app.include_router(sites_built_f2dq_router)
    # JSON aggregate GET /api/dbt/projects/{name} that mirrors
    # the HTML dbt-projects console. Mounted BEFORE the dbt-engine
    # router so the GET on /projects/{name} wins on the same prefix —
    # the engine only owns /projects/{name}/compile,
    # /compile-status, /cache/invalidate (all sub-paths).
    app.include_router(dbt_project_summary_router)
    # Single-compile engine. Mounted at /api/dbt/* alongside
    # the dbt-init / dbt-mgmt surfaces so operators can trigger a
    # compile from one canonical endpoint.
    app.include_router(dbt_engine_router)
    # Admin-gated diagnostics surface. Reads from the in-process
    # ring buffer populated by ``app.logging_.config.append_to_buffer`` so
    # an operator can "see what just happened" without a Loki query.
    from app.routers.diagnostics import router as diagnostics_router
    app.include_router(diagnostics_router)

    # MCP endpoint for the data-mcp-hub gateway. Registered before the SPA
    # catch-all so ``/mcp`` is never answered with index.html.
    from starlette.routing import Route

    from app.mcp import McpEndpoint

    _mcp_endpoint = McpEndpoint()
    app.router.routes.append(Route("/mcp", endpoint=_mcp_endpoint))
    app.router.routes.append(Route("/mcp/", endpoint=_mcp_endpoint))

    static_dir = Path(__file__).resolve().parent.parent / "static"
    if not static_dir.exists():
        # In dev, the SPA build lives at <service>/frontend/dist.
        frontend_dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
        if frontend_dist.exists():
            static_dir = frontend_dist
    if static_dir.exists():
        # SPA history-mode routing: serve real static assets from ``static_dir``
        # when they exist, otherwise fall back to ``index.html`` so the React
        # router can handle paths like ``/login``, ``/catalog/...``, etc.
        # Mounting StaticFiles at "/" first means real files (``/assets/*.js``,
        # ``/favicon.ico``, ``/logo-light.png``) are served directly. The
        # catch-all route below handles unknown paths and routes them to
        # ``index.html``.
        index_html = static_dir / "index.html"

        # Build-hashed bundles under assets/ never change, so browsers may
        # keep them. Everything else (index.html and the unhashed f2dc-spa
        # scripts) must be revalidated, or a deploy keeps serving the old UI.
        _SPA_REVALIDATE = {"Cache-Control": "no-cache"}
        _SPA_IMMUTABLE = {"Cache-Control": "public, max-age=31536000, immutable"}

        def _spa_cache_headers(path: str) -> dict[str, str]:
            return _SPA_IMMUTABLE if path.startswith("assets/") else _SPA_REVALIDATE

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa_catch_all(full_path: str, request: Request):
            # Never shadow the API surface.
            if full_path.startswith("api/") or full_path == "api":
                return JSONResponse(
                    status_code=404,
                    content={"detail": "Not Found"},
                )
            # If the file actually exists on disk, serve it directly so we
            # don't get the HTML for things like /robots.txt or /manifest.json
            # that may live in the static dir.
            from app.services.shared.paths import safe_join_or_none  # noqa: PLC0415

            candidate = safe_join_or_none(static_dir, full_path)
            if candidate is not None and candidate.is_file():
                return FileResponse(
                    str(candidate), headers=_spa_cache_headers(full_path)
                )
            # Otherwise, hand the path to the SPA's history-mode router.
            if index_html.is_file():
                return FileResponse(str(index_html), headers=_SPA_REVALIDATE)
            return JSONResponse(
                status_code=404,
                content={"detail": "frontend not built"},
            )

        # Mount last so it serves real static assets the catch-all didn't
        # recognise (anything that wasn't matched by /api or the catch-all).
        app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="spa")

    @app.get("/api", include_in_schema=False)
    def api_root() -> JSONResponse:
        return JSONResponse(
            {
                "service": "control-plane",
                "version": app.version,
                "docs": "/docs",
            }
        )

    from app.services.shared.paths import UnsafePathError  # noqa: PLC0415

    @app.exception_handler(UnsafePathError)
    async def unsafe_path(request, exc):  # noqa: ANN001
        return JSONResponse(status_code=400, content={"detail": "invalid name or path"})

    @app.exception_handler(Exception)
    async def unhandled(request, exc):  # noqa: ANN001
        logger.exception("unhandled error: %s", exc)
        return JSONResponse(
            status_code=500,
            content={"error": "internal_error", "detail": "internal error; see the control plane logs"},
        )

    return app


app = create_app()

"""Iframe route metadata (Stage 16).

The SPA renders these iframes; this router only serves the iframe metadata
endpoints and (optionally) a signed OIDC-fronted URL helper for each iframe.

Each spec declares an *iframe path* (what the SPA mounts) and a ``base_url``
(what the iframe loads). ``external=True`` is a hint to the SPA that the
target opens outside the platform's SSO boundary — e.g. BigQuery console,
GitLab, GCP — and the SPA renders an external-link affordance instead of a
sandboxed iframe.
"""
from __future__ import annotations

import logging
import os
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_db
from app.deps import current_user
from app.security.keycloak import Principal, get_current_principal
from app.security.rbac_map import (
    DATA_CATALOG_GROUP,
    DATA_MANIPULATION_GROUP,
    DATA_ORCHESTRATION_GROUP,
    DATA_PLATFORM_GROUP,
    DATA_PLATFORM_STATS_GROUP,
    DATA_QUALITY_GROUP,
    DATA_REPLICATION_GROUP,
    DATA_STREAMING_GROUP,
)
from app.services.streaming import streaming_available
from app.services.stats.cache import cached, invalidate_prefix

logger = logging.getLogger("control_plane.iframes")
router = APIRouter(prefix="/api/iframes", tags=["iframes"])


class IframeSpec(BaseModel):
    path: str
    title: str
    group: str
    allowed_roles: list[str] = ["admin", "user", "viewer"]
    base_url: str
    # When True, the SPA renders the entry as an external link (open in new tab)
    # rather than a sandboxed iframe. Use for surfaces that don't sit behind
    # the platform's OIDC and cannot be safely embedded.
    external: bool = False
    # How the SPA keeps the embedded app's theme in step with the control
    # plane: an app name from ``app.routers.theme_bridge`` for apps that store
    # their theme, or ``color-scheme`` for apps that follow the frame's
    # light/dark mode.
    theme_sync: str | None = None
    # Optional short hint shown in the SPA tile (helps the user know what they'll see).
    hint: str | None = None
    # Sort weight — lower comes first in the sidebar.
    order: int = 100
    # RBAC. List of Keycloak group paths that the user must
    # belong to (case-insensitive, endswith) in order to see this iframe
    # in the sidebar. Empty list = visible to every authenticated user.
    # The single ``group`` field above is kept for back-compat (it's
    # the legacy primary group); we OR the two checks so existing
    # entries keep working unchanged.
    required_groups: list[str] = []
    overridable: bool = False


# ---------------------------------------------------------------------------
# Iframe registry
# ---------------------------------------------------------------------------
# Paths are *internal SPA routes* (mounted under /<path>). base_url defaults
# are in-cluster service hostnames that may be overridden by env vars or
# ConfigMap entries (e.g. AIRBYTE_API_URL, GRAFANA_BASE_URL).
# ---------------------------------------------------------------------------

# Warehouse consoles per platform_dwh: (sidebar title, default URL when the chart sets none).
WAREHOUSE_CONSOLES: dict[str, tuple[str, str]] = {
    "bigquery": ("BigQuery", "https://console.cloud.google.com/bigquery"),
    "snowflake": ("Snowflake", "https://app.snowflake.com/"),
    "motherduck": ("MotherDuck", "https://app.motherduck.com/"),
    "redshift": ("Redshift", "https://console.aws.amazon.com/redshiftv2/"),
    "fabric": ("Microsoft Fabric", "https://app.fabric.microsoft.com/"),
}


def warehouse_console_url() -> str:
    """The configured warehouse's console; BigQuery keeps its project-scoped URL from the chart."""
    default = WAREHOUSE_CONSOLES.get(settings.platform_dwh, ("", ""))[1]
    if settings.platform_dwh == "bigquery":
        return os.getenv("BIGQUERY_CONSOLE_URL") or default
    return os.getenv("WAREHOUSE_CONSOLE_URL") or default


IFRAMES: list[IframeSpec] = [
    # ---- Platform (in-platform integrations) -------------------------------
    IframeSpec(
        path="/data-replication",
        title="Data Replication",
        group=DATA_REPLICATION_GROUP,
        required_groups=["Data Platform Services/Data_Replication"],
        base_url=(settings.airbyte_api_url or "http://airbyte-airbyte-server-svc.data-replication.svc.cluster.local:8001").split("/api/")[0],
        hint="Airbyte — move data between sources and the warehouse",
        theme_sync="airbyte",
        order=10,
    ),
    *(
        [
            IframeSpec(
                path="/data-streaming",
                title="Data Streaming",
                group=DATA_STREAMING_GROUP,
                required_groups=["Data Platform Services/Data_Streaming"],
                base_url=settings.data_streaming_url or "",
                hint="SeaTunnel — change data capture from databases into the warehouse",
                order=11,
            )
        ]
        if streaming_available()
        else []
    ),
    IframeSpec(
        path="/data-modeling",
        title="Data Modeling",
        group=DATA_MANIPULATION_GROUP,
        required_groups=["Data Platform Services/Data_Manipulation"],
        base_url=os.getenv("DATA_MANIPULATION_URL", "http://data-manipulation-coder.data-manipulation.svc.cluster.local"),
        hint="Browser-based IDE for dbt SQL models",
        theme_sync="color-scheme",
        order=20,
    ),
    IframeSpec(
        path="/data-orchestration",
        title="Data Orchestration",
        group=DATA_ORCHESTRATION_GROUP,
        required_groups=["Data Platform Services/Data_Orchestration"],
        base_url=settings.data_orchestrator_base_url,
        hint="Airflow — schedule and monitor pipelines",
        order=30,
    ),
    IframeSpec(
        path="/data-quality",
        title="Data Quality",
        group=DATA_QUALITY_GROUP,
        required_groups=["Data Platform Services/Data_Quality"],
        base_url="/data-quality",
        hint="f2dq — freshness, volume and anomaly checks",
        order=40,
    ),
    IframeSpec(
        path="/data-catalog",
        title="Data Catalog",
        group=DATA_CATALOG_GROUP,
        required_groups=["Data Platform Services/Data_Catalog"],
        base_url="/data-catalog",
        hint="f2dc — model documentation and lineage",
        order=50,
    ),
    IframeSpec(
        path="/data-governance",
        title="Data Governance",
        group=DATA_PLATFORM_GROUP,
        required_groups=["Data Platform Services/Data_Governance"],
        base_url=os.getenv("DATAHUB_FRONTEND_URL", "http://data-governance-datahub-frontend.data-governance.svc.cluster.local:9002"),
        hint="DataHub — glossary, ownership and lineage",
        theme_sync="datahub",
        order=60,
    ),
    IframeSpec(
        path="/data-analysis",
        title="Data Analysis",
        group=DATA_PLATFORM_GROUP,
        required_groups=["Data Platform Services/Data_Analysis"],
        base_url=os.getenv("BI_URL") or os.getenv("LIGHTDASH_URL", ""),
        hint="BI dashboards on dbt models",
        order=70,
    ),

    # ---- Operations (iframes + external) -----------------------------------
    IframeSpec(
        path="/data-platform-monitoring",
        title="Data Platform Monitoring",
        group=DATA_PLATFORM_GROUP,
        required_groups=["Data Platform Services/Platform_Monitoring"],
        base_url=os.getenv("GRAFANA_BASE_URL", settings.grafana_base_url or "https://grafana.data.fast2.dev"),
        hint="Grafana — cluster, pipeline and warehouse metrics",
        order=80,
    ),
    IframeSpec(
        path="/data-platform-storage",
        title="Data Platform Storage",
        group=DATA_PLATFORM_GROUP,
        required_groups=["Data Platform Services/Data_Platform"],
        base_url=os.getenv("MINIO_CONSOLE_URL", "https://s3.console.data.fast2.dev"),
        # Labelled RustFS in the UI. The underlying
        # ingress host (s3.data.fast2.dev / s3.console.data.fast2.dev)
        # stays as-is because the RustFS ingress is not yet wired up.
        hint="RustFS / S3 — dbt artifacts and shared buckets",
        order=90,
    ),
    IframeSpec(
        path="/data-platform-workflows",
        title="Pipeline Orchestration",
        group=DATA_PLATFORM_GROUP,
        required_groups=["Data Platform Services/Data_Platform"],
        base_url=os.getenv("ARGO_WORKFLOWS_URL", "https://workflows.data.fast2.dev"),
        hint="Argo Workflows — CI/CD & declarative batch jobs",
        order=100,
    ),

    # ---- External links (open in new tab; cannot be safely embedded) ------
    IframeSpec(
        path="/data-repository",
        title="Data Repository",
        group=DATA_PLATFORM_GROUP,
        required_groups=["Data Platform Services/Data_Platform"],
        base_url=os.getenv("GITLAB_BASE_URL", ""),
        external=True,
        hint="GitHub — code, pull requests and CI",
        order=110,
    ),
    IframeSpec(
        path="/bigquery",
        title=WAREHOUSE_CONSOLES.get(settings.platform_dwh, ("Data Warehouse", ""))[0],
        group=DATA_PLATFORM_STATS_GROUP,
        required_groups=["Data Platform Services/Data_Platform_Stats"],
        base_url=warehouse_console_url(),
        external=True,
        overridable=True,
        hint=f"{WAREHOUSE_CONSOLES.get(settings.platform_dwh, ('Data Warehouse', ''))[0]} console (opens in new tab)",
        order=120,
    ),
    IframeSpec(
        path="/google-cloud",
        title="Google Cloud Platform",
        group=DATA_PLATFORM_GROUP,
        required_groups=["Data Platform Services/Data_Platform"],
        base_url=os.getenv("GCP_CONSOLE_URL", ""),
        external=True,
        overridable=True,
        hint="GCP console (opens in new tab)",
        order=130,
    ),
    # /vault is not in the user-facing sidebar — Vault is
    # admin-only and mounts inside /admin/vault via the
    # /api/admin/vault/iframe endpoint (see app/routers/admin.py). The
    # SPA keeps /vault as a no-op stub so legacy links don't 404, but it
    # is no longer listed by /api/iframes/specs.
]
if not settings.analysis_enabled:
    IFRAMES = [spec for spec in IFRAMES if spec.path != "/data-analysis"]


@router.get("/specs")
async def list_iframe_specs(
    principal: Principal = Depends(get_current_principal),
    user=Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    """Return the iframe specs the current user is allowed to see.

    Auth comes via ``current_user`` (401 if no JWT). The principal carries
    the resolved groups/roles from Keycloak. Admin realm role / group ⇒ all
    iframes visible. The list is ordered by ``order`` then ``title``.

    Caching: results are cached per-user (key = ``iframes:{groups_hash}``)
    for 5 minutes. Invalidation is best-effort on logout and on RBAC change.
    """
    groups = sorted({g.strip("/") for g in (principal.group_paths or [])})
    is_admin = bool(principal.is_admin)
    # Stable key derived from the user's group set so the cache hit rate is
    # high even with many users in the same groups.
    groups_hash = "admin" if is_admin else ",".join(groups) or "_none_"
    cache_key = f"iframes:{groups_hash}"

    async def _produce() -> list[dict[str, Any]]:
        from app.services.link_overrides import effective_url, load_link_overrides

        overrides = await load_link_overrides(db)
        out: list[dict[str, Any]] = []
        for spec in IFRAMES:
            # RBAC: admin OR legacy single-group match OR any
            # of the spec's ``required_groups`` matches one of the
            # user's normalised groups (case-insensitive endswith).
            legacy_match = spec.group.strip("/") in groups
            required_match = False
            if spec.required_groups:
                user_norm = [g.lower() for g in groups]
                for rg in spec.required_groups:
                    needle = rg.strip("/").lower()
                    if any(g == needle or g.endswith("/" + needle) for g in user_norm):
                        required_match = True
                        break
            if is_admin or legacy_match or required_match:
                item = spec.model_dump()
                item["base_url"] = effective_url(spec, overrides)
                # An external link with no URL does not exist in this environment (e.g. GCP on-prem).
                if spec.external and not item["base_url"]:
                    continue
                out.append(item)
        out.sort(key=lambda s: (s.get("order", 100), s["title"]))
        return out

    return await cached(cache_key, ttl=300, producer=_produce)


async def invalidate_iframe_cache_for_everyone() -> int:
    """Drop the cached iframe spec sets for all users.

    Call this when the IFRAMES list changes (e.g. after adding a new
    integration) to avoid serving a stale list to users for 5 minutes.
    """
    return await invalidate_prefix("iframes:")

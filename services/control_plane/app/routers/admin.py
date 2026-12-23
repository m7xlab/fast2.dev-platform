"""Admin router — feature flags, dbt operator toggles and iframe endpoints.

Exposes runtime feature flags (admin-only, dynamic), the dbt operator
toggle list, and the Vault + Keycloak admin-console iframe URLs.

Flags are persisted to the
``control_plane.admin_feature_flags`` Postgres table (one row per
category, JSONB ``value``). The previous JSON-file store
(``/tmp/control-plane/feature_flags.json``) was per-pod and ephemeral,
so a rolling deploy reset every operator toggle. A 5-second in-process
cache sits in front of the table so the read path doesn't hit the DB
on every request; ``PATCH`` / ``POST /reset`` invalidate the cache so
subsequent reads pick up the new state within 5 s on every replica.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_db
from app.security.keycloak import Principal, get_current_principal

logger = logging.getLogger("control_plane.admin")
router = APIRouter(prefix="/api/admin", tags=["admin"])

# -----------------------------------------------------------------------------
# In-process flag store (Postgres-backed, 5-second TTL cache)
# -----------------------------------------------------------------------------

# Modules shown in the admin panel. The boolean next to each one indicates
# whether the module is currently enabled (defaults match the legacy env-var
# defaults in `app/routers/configuration.py`).
DEFAULT_FLAGS: dict[str, bool] = {
    "enable_dbt_init": True,
    "enable_stats_bq_audit": True,
    "enable_quality": True,
    "enable_catalog": True,
    "enable_lightdash": True,
    "enable_dbt_ide": True,
    "enable_airflow": True,
    "enable_minio": True,
}

# dbt operators (rendered as a separate "Operators" panel).
# Keys MUST match POST /api/dbt/init/{op} and platform-defaults (`k8s|gke|api|bash`).
# Env FEATURE_*_OPERATOR values seed defaults; runtime toggles live in the snap.
def _default_operators() -> dict[str, bool]:
    return {
        "k8s": True,  # POST /api/dbt/init/k8s — always bootstrapped on
        "gke": bool(settings.feature_gke_operator),
        "api": bool(settings.feature_api_operator),
        "bash": bool(settings.feature_bash_operator),
    }


DEFAULT_OPERATORS: dict[str, bool] = _default_operators()

# Legacy admin/DB key → canonical operator id.
_OPERATOR_KEY_ALIASES: dict[str, str] = {
    "kubernetes": "k8s",
}


def normalize_operator_key(key: str) -> str:
    """Map legacy ``kubernetes`` → ``k8s``; pass through known ops unchanged."""
    k = (key or "").strip().lower()
    return _OPERATOR_KEY_ALIASES.get(k, k)


def _canonicalize_operators(raw: dict[str, Any]) -> dict[str, bool]:
    """Merge a persisted/PATCH operators dict onto defaults with alias remap."""
    merged = _default_operators()
    for k, v in raw.items():
        canon = normalize_operator_key(str(k))
        if canon in merged:
            merged[canon] = bool(v)
    return merged


# Category keys persisted in the ``admin_feature_flags.key`` PK column.
_CATEGORY_FLAGS = "flags"
_CATEGORY_OPERATORS = "operators"
_CACHE_TTL_SECONDS = 5.0

_lock = threading.RLock()
_cached_snap: dict[str, dict[str, bool]] | None = None
_cached_at: float = 0.0
# Legacy JSON-file path kept for one release so a downgrade still
# surfaces the old (now-orphaned) file at a glance. We never read or
# write to it from this module any more.
_LEGACY_FLAGS_PATH = "/tmp/control-plane/feature_flags.json"


def _default_snap() -> dict[str, dict[str, bool]]:
    return {
        _CATEGORY_FLAGS: dict(DEFAULT_FLAGS),
        _CATEGORY_OPERATORS: _default_operators(),
    }


def _admin_feature_flag_model():
    """Late-bound import so the model is registered for Alembic without
    coupling module load to DB availability at import time."""
    from app.models.feature_flags import AdminFeatureFlag

    return AdminFeatureFlag


async def _load_from_db(db: AsyncSession) -> dict[str, dict[str, bool]]:
    """SELECT value … FROM control_plane.admin_feature_flags.

    Missing categories fall back to the in-code defaults so a fresh
    install (no rows yet) renders the admin panel with every toggle on.
    """
    snap = _default_snap()
    AdminFeatureFlag = _admin_feature_flag_model()
    rows = (
        await db.execute(
            select(AdminFeatureFlag.key, AdminFeatureFlag.value)
        )
    ).all()
    for key, value in rows:
        if key == _CATEGORY_FLAGS and isinstance(value, dict):
            merged = dict(DEFAULT_FLAGS)
            merged.update({k: bool(v) for k, v in value.items() if k in DEFAULT_FLAGS})
            snap[_CATEGORY_FLAGS] = merged
        elif key == _CATEGORY_OPERATORS and isinstance(value, dict):
            snap[_CATEGORY_OPERATORS] = _canonicalize_operators(value)
    return snap


def _invalidate_cache() -> None:
    """Drop the in-process cache so the next read re-fetches from Postgres."""
    global _cached_snap, _cached_at
    with _lock:
        _cached_snap = None
        _cached_at = 0.0


async def _get_snap(db: AsyncSession) -> dict[str, dict[str, bool]]:
    """Return the cached snap; refresh after ``_CACHE_TTL_SECONDS``.

    Cache is process-local — it cannot replace cross-replica
    consistency. A ``PATCH`` on replica A invalidates A's cache; B will
    still serve its stale snap for at most 5 s, after which it will
    re-read from Postgres and pick up A's write. That's the same
    window the legacy JSON-file store had on a single pod and is well
    inside the operator's tolerance.
    """
    global _cached_snap, _cached_at
    now = time.monotonic()
    with _lock:
        if _cached_snap is not None and (now - _cached_at) < _CACHE_TTL_SECONDS:
            return _cached_snap
        snap = await _load_from_db(db)
        _cached_snap = snap
        _cached_at = now
        return _cached_snap


async def _upsert_category(
    db: AsyncSession,
    category: str,
    value: dict[str, bool],
    updated_by: str | None,
) -> None:
    """INSERT … ON CONFLICT (key) DO UPDATE.

    ``updated_at`` is set by the ``now()`` server default on the first
    write and refreshed by ``now()`` on every subsequent write so the
    row always reflects the last admin who touched it.
    """
    AdminFeatureFlag = _admin_feature_flag_model()
    stmt = pg_insert(AdminFeatureFlag).values(
        key=category,
        value=value,
        updated_by=updated_by,
    )
    # ``now()`` here bypasses SQLAlchemy's parameter binding so the
    # Postgres server applies the same ``server_default`` expression on
    # the conflict path that it does on first insert.
    from sqlalchemy import text as sa_text

    stmt = stmt.on_conflict_do_update(
        index_elements=[AdminFeatureFlag.key],
        set_={
            "value": stmt.excluded.value,
            "updated_at": sa_text("now()"),
            "updated_by": stmt.excluded.updated_by,
        },
    )
    await db.execute(stmt)
    await db.commit()
    _invalidate_cache()


def _require_admin(p: Principal) -> None:
    if not p.is_admin:
        raise HTTPException(status_code=403, detail="admin only")


@router.get("/flags")
async def get_flags(
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Return all module flags + dbt operator flags. Admin-only."""
    _require_admin(principal)
    snap = await _get_snap(db)
    return snap


@router.patch("/flags")
async def patch_flag(
    payload: dict[str, Any],
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Toggle one or more flags. Admin-only.

    Body shape::

        {
          "flags":    {"enable_lightdash": false},
          "operators": {"k8s": true, "gke": false}
        }

    Both sub-objects are optional; missing sections are left untouched.
    Legacy key ``kubernetes`` is accepted and remapped to ``k8s``.
    """
    _require_admin(principal)
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="body must be object")

    snap = await _get_snap(db)
    with _lock:
        if "flags" in payload and isinstance(payload["flags"], dict):
            for k, v in payload["flags"].items():
                if k not in snap["flags"]:
                    raise HTTPException(status_code=400, detail=f"unknown flag {k!r}")
                snap["flags"][k] = bool(v)
        if "operators" in payload and isinstance(payload["operators"], dict):
            known = set(_default_operators())
            for k in payload["operators"]:
                canon = normalize_operator_key(str(k))
                if canon not in known:
                    raise HTTPException(status_code=400, detail=f"unknown operator {k!r}")
            snap["operators"] = _canonicalize_operators(
                {**snap["operators"], **payload["operators"]}
            )
        if "flags" in payload:
            await _upsert_category(db, _CATEGORY_FLAGS, snap["flags"], principal.sub)
        if "operators" in payload:
            await _upsert_category(
                db, _CATEGORY_OPERATORS, snap["operators"], principal.sub
            )
    return snap


@router.post("/reset")
async def reset_flags(
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Restore defaults. Admin-only."""
    _require_admin(principal)
    snap = _default_snap()
    await _upsert_category(db, _CATEGORY_FLAGS, snap["flags"], principal.sub)
    await _upsert_category(db, _CATEGORY_OPERATORS, snap["operators"], principal.sub)
    return snap


async def require_dbt_operator_enabled(db: AsyncSession, operator: str) -> str:
    """Gate dbt-init on ``enable_dbt_init`` + the matching operator snap flag.

    Returns the canonical operator id (``kubernetes`` → ``k8s``).
    Env ``FEATURE_*_OPERATOR`` values only seed ``_default_operators``;
    the Postgres-backed snap is authoritative at request time.
    """
    snap = await _get_snap(db)
    if not snap[_CATEGORY_FLAGS].get("enable_dbt_init", True):
        raise HTTPException(status_code=403, detail="enable_dbt_init is disabled")
    canon = normalize_operator_key(operator)
    if canon not in _default_operators():
        raise HTTPException(status_code=400, detail=f"unknown operator {operator!r}")
    if not snap[_CATEGORY_OPERATORS].get(canon, False):
        raise HTTPException(
            status_code=403,
            detail=f"operator {canon!r} is disabled",
        )
    return canon


# -----------------------------------------------------------------------------
# Iframe endpoints — admin-only URLs for embedded Vault + Keycloak.
# The admin SPA mounts these inside <iframe src=…>. Vault and Keycloak are
# reached through the user's OIDC session, so we don't sign anything new —
# we just resolve the base URL from env / ConfigMap and hand it back.
# -----------------------------------------------------------------------------


def _vault_default_url() -> str:
    """Pick the Vault UI URL for embedding inside the admin panel iframe.

    Vault is served through the in-cluster reverse-proxy
    at ``/api/vault-proxy/`` so the browser sees a same-origin URL and
    reuses the user's existing OIDC cookies. The proxy forwards to
    ``http://vault-ui.vault.svc.cluster.local:8200`` server-side and
    strips the headers Vault sends to prevent embedding.

    Resolution order (first wins):
      1. ``VAULT_PROXY_PUBLIC_URL`` env — explicit override. Set to a
         vanity path (e.g. ``/vault-public``) only when the operator
         explicitly wants to expose Vault via a non-default route.
      2. ``VAULT_PROXY_PUBLIC_URL`` setting — chart-rendered default
         (``/api/vault-proxy``). WINS over the legacy VAULT_BASE_URL
         so the broken ``https://vault.data.fast2.dev`` legacy default
         no longer leaks into the iframe.
      3. ``VAULT_BASE_URL`` env / ``vault_base_url`` setting — legacy
         path, only honoured when the proxy is explicitly disabled
         (i.e. ``VAULT_PROXY_PUBLIC_URL`` is set to empty string).
    """
    # Vault UI hardcodes rootURL=/ui/ and API=/v1/. The control
    # plane proxies those paths directly (admin-gated), so the iframe
    # loads ``/ui/vault/auth?...``. Empty VAULT_PROXY_PUBLIC_URL means
    # "use /ui root proxy".
    override_env = os.getenv("VAULT_PROXY_PUBLIC_URL")
    if override_env is not None and override_env.strip() != "":
        return override_env.rstrip("/") + "/ui/vault/auth?with=oidc"
    if settings.vault_proxy_public_url and settings.vault_proxy_public_url.strip():
        base = settings.vault_proxy_public_url.rstrip("/")
        if base.endswith("/ui") or base == "/ui":
            return base + "/vault/auth?with=oidc"
        return base + "/ui/vault/auth?with=oidc"
    return "/ui/vault/auth?with=oidc"


def _keycloak_admin_default_url() -> str:
    """Pick the Keycloak admin-console URL.

    Resolution order (first wins):
      1. ``KEYCLOAK_ADMIN_URL`` env / ``keycloak_admin_url`` setting
         (e.g. https://login.data.fast2.dev/admin/master/console/).
      2. Derived from ``keycloak_issuer`` — replace the host with the
         "login" subdomain and append the admin console path.
      3. Empty string — the SPA renders a "Not configured" placeholder.
    """
    explicit = settings.keycloak_admin_url or os.getenv("KEYCLOAK_ADMIN_URL")
    if explicit:
        return explicit.rstrip("/") + "/"
    issuer = (settings.keycloak_issuer or "").rstrip("/")
    realm = settings.keycloak_realm or "master"
    if not issuer:
        return ""
    # issuer looks like https://login.data.fast2.dev/realms/<realm>
    # strip the realms/<realm> suffix and append /admin/<realm>/console/
    parts = issuer.split("/realms/", 1)
    base = parts[0] if parts else issuer
    return f"{base}/admin/{realm}/console/"


@router.get("/vault/iframe")
async def vault_iframe(
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    """Return the URL for embedding the Vault UI inside the admin panel.

    Admin-only. The returned ``base_url`` can be mounted directly as an
    ``<iframe src=…>``; the user's OIDC session is reused via cookies so
    no additional auth handshake is required.
    """
    _require_admin(principal)
    base_url = _vault_default_url()
    expires = datetime.now(timezone.utc) + timedelta(minutes=15)
    return {
        "base_url": base_url,
        "expires_at": expires.isoformat(),
        "label": "Vault",
        "hint": "Secrets & credentials (OIDC-fronted).",
    }


@router.get("/keycloak/iframe")
async def keycloak_iframe(
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    """Return the URL for embedding the Keycloak admin console.

    Admin-only. The returned ``base_url`` is the realm admin console;
    the user's OIDC session is reused via cookies so no separate login
    is required. When the cluster has not configured
    ``KEYCLOAK_ADMIN_URL`` or ``keycloak_issuer`` we return an empty
    ``base_url`` so the SPA can render a graceful "Not configured" tile.
    """
    _require_admin(principal)
    base_url = _keycloak_admin_default_url()
    return {
        "base_url": base_url,
        "label": "Keycloak",
        "hint": "Realm administration console.",
        "configured": bool(base_url),
    }


def _stackgres_admin_default_url() -> str:
    """StackGres web console URL from ``STACKGRES_ADMIN_URL``, or "" when not set."""
    url = (settings.stackgres_admin_url or os.getenv("STACKGRES_ADMIN_URL") or "").strip()
    return url if url.startswith("https://") else ""


@router.get("/stackgres/iframe")
async def stackgres_iframe(
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    """Return the URL for embedding the StackGres web console. Admin-only."""
    _require_admin(principal)
    base_url = _stackgres_admin_default_url()
    return {
        "base_url": base_url,
        "label": "StackGres",
        "hint": "PostgreSQL clusters, backups and operations.",
        "configured": bool(base_url),
        "theme_sync": "stackgres",
    }


def _workspaces_admin_default_url() -> str:
    """JupyterHub admin page for the IDE workspaces, or "" when Data Modeling is not deployed.

    ``DATA_MANIPULATION_ADMIN_URL`` comes from the chart. Installs made before the fix carry
    ``https://ide.<domain>/admin``; JupyterHub serves its admin page under ``/hub/admin``.
    """
    url = (os.getenv("DATA_MANIPULATION_ADMIN_URL") or "").strip().rstrip("/")
    if not url.startswith("https://"):
        return ""
    if url.endswith("/admin") and not url.endswith("/hub/admin"):
        url = url[: -len("/admin")] + "/hub/admin"
    return url


@router.get("/workspaces/iframe")
async def workspaces_iframe(
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    """Return the JupyterHub admin page for the IDE workspaces.

    Admin-only. JupyterHub signs the user in with the same Keycloak session and allows the
    console to frame it (``frame-ancestors``). ``configured`` is false when Data Modeling is
    not deployed.
    """
    _require_admin(principal)
    base_url = _workspaces_admin_default_url()
    return {
        "base_url": base_url,
        "label": "Workspaces",
        "hint": "IDE workspaces: users, running servers, start and stop.",
        "configured": bool(base_url),
    }


@router.get("/keycloak/groups")
async def keycloak_groups(
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    """Admin-only: live Keycloak realm group paths for the iframe-site form.

    Flattens nested groups (e.g. ``Access Management/Users``) via the
    Keycloak Admin API. Falls back to a static allow-list when admin
    credentials are not configured — see
    ``app.services.keycloak_admin``.
    """
    _require_admin(principal)
    from app.services.keycloak_admin import list_realm_group_paths  # noqa: PLC0415

    paths, source = await list_realm_group_paths()
    return {"items": paths, "source": source}


@router.get("/platform-version")
async def get_platform_version(
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    _require_admin(principal)
    from app.services.platform_version import platform_version_status  # noqa: PLC0415

    return await platform_version_status()

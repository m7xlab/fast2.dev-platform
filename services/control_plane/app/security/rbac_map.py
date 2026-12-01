"""Single source of truth for RBAC route gating (Stage 3).

Entries were originally derived from the removed legacy User Console Flask routes.

The ``SPA_PATH`` keys are the React routes that need server-side enforcement.
``API_PATH`` keys are the FastAPI router prefixes that the dependency enforces.

Removed:
  * ``/homepage`` (L777-L848) -> replaced by ``/``
  * ``follow_mode`` / ``iframe_mode`` / ``light_dark_mode`` toggles (L1499-L1553)
  * ``/crazy`` debug route (L535-L587)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

# Canonical Keycloak group paths — match the Flask app.py strings exactly.
DATA_PLATFORM_GROUP = "/Data Platform Services/Data_Platform"
DATA_PROJECT_INIT_GROUP = "/Data Platform Services/Data_Project_Initialization"
DATA_PROJECT_MGMT_GROUP = "/Data Platform Services/Data_Project_Management"
DATA_PLATFORM_STATS_GROUP = "/Data Platform Services/Data_Platform_Stats"
DATA_MANIPULATION_GROUP = "/Data Platform Services/Data_Manipulation"
DATA_REPLICATION_GROUP = "/Data Platform Services/Data_Replication"
DATA_STREAMING_GROUP = "/Data Platform Services/Data_Streaming"
DATA_ORCHESTRATION_GROUP = "/Data Platform Services/Data_Orchestration"
DATA_QUALITY_GROUP = "/Data Platform Services/Data_Quality"
DATA_CATALOG_GROUP = "/Data Platform Services/Data_Catalog"

# Realm roles (case-insensitive — Keycloak standard roles).
ROLE_ADMIN = "admin"
ROLE_USER = "user"
ROLE_VIEWER = "viewer"


@dataclass(frozen=True)
class RoutePolicy:
    mandatory_group: str | None  # None = authenticated only
    allowed_roles: frozenset[str]

    def matches(self, *, is_admin: bool, group_paths: Sequence[str], realm_roles: Sequence[str]) -> bool:
        if is_admin:
            return True
        if self.allowed_roles and (set(realm_roles) & self.allowed_roles):
            return True
        if self.mandatory_group is None:
            return True
        mp = self.mandatory_group.strip("/")
        return any(g.strip("/") == mp for g in group_paths)


# Map of API path-prefix -> RoutePolicy. Order matters: first match wins.
API_POLICIES: tuple[tuple[str, RoutePolicy], ...] = (
    # --- DBT ---
    ("/api/dbt/init",       RoutePolicy(DATA_PROJECT_INIT_GROUP, frozenset({ROLE_ADMIN, ROLE_USER}))),
    ("/api/dbt/manage",     RoutePolicy(DATA_PROJECT_MGMT_GROUP, frozenset({ROLE_ADMIN, ROLE_USER}))),
    # --- Single dbt compile action (shared by f2dc + f2dq) ---
    # Read endpoints are DATA_PROJECT_MGMT_GROUP; the destructive
    # ``/compile`` + ``/cache/invalidate`` paths additionally require
    # admin (enforced via :func:`require_admin` in the router).
    ("/api/dbt/engine",     RoutePolicy(DATA_PROJECT_MGMT_GROUP, frozenset({ROLE_ADMIN, ROLE_USER}))),
    # --- Stats ---
    ("/api/stats",          RoutePolicy(DATA_PLATFORM_STATS_GROUP, frozenset({ROLE_ADMIN, ROLE_USER, ROLE_VIEWER}))),
    ("/api/streaming",      RoutePolicy(DATA_STREAMING_GROUP, frozenset({ROLE_ADMIN}))),
    # --- Catalog (dbdocs-style) ---
    ("/api/catalog",        RoutePolicy(DATA_CATALOG_GROUP, frozenset({ROLE_ADMIN, ROLE_USER, ROLE_VIEWER}))),
    # --- Quality (f2dq) ---
    # Gate BOTH /api/quality/* (legacy alias) AND /api/f2dq/* (canonical) under the same DATA_QUALITY
    # group policy. The /api/quality prefix is checked first because it
    # is more specific.
    ("/api/quality",        RoutePolicy(DATA_QUALITY_GROUP, frozenset({ROLE_ADMIN, ROLE_USER, ROLE_VIEWER}))),
    ("/api/f2dq",           RoutePolicy(DATA_QUALITY_GROUP, frozenset({ROLE_ADMIN, ROLE_USER, ROLE_VIEWER}))),
    # --- Configuration ---
    ("/api/configuration",  RoutePolicy(DATA_PLATFORM_GROUP, frozenset({ROLE_ADMIN}))),
    # --- Vault ---
    ("/api/vault",          RoutePolicy(DATA_PLATFORM_GROUP, frozenset({ROLE_ADMIN}))),
)


def policy_for(path: str) -> RoutePolicy | None:
    for prefix, policy in API_POLICIES:
        if path == prefix or path.startswith(prefix + "/"):
            return policy
    return None


def is_destructive(method: str) -> bool:
    """DELETE / POST / PUT / PATCH are destructive methods."""
    return method.upper() in {"DELETE", "POST", "PUT", "PATCH"}

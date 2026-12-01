"""Re-export the OIDC helpers for a stable import surface."""
from app.security.keycloak import (  # noqa: F401
    Principal,
    get_current_principal,
    require_admin,
    require_data_platform,
)

__all__ = [
    "Principal",
    "get_current_principal",
    "require_admin",
    "require_data_platform",
]

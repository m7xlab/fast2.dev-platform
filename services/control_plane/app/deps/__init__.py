"""FastAPI dependency re-exports.

Splitting this into ``app.deps.*`` keeps imports tidy: routers write
``from app.deps import get_db, current_user`` instead of two deep paths.
"""
from app.db import get_db  # noqa: F401
from app.security.dependencies import (  # noqa: F401
    current_user,
    require_role,
    require_can_run,
    require_can_edit,
    require_group,
    require_group_with_role,
    require_admin,
    require_data_platform,
)
from app.security.keycloak import Principal  # noqa: F401

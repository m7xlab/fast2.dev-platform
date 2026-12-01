"""Auth dependency for the package-manager FastAPI app."""
from __future__ import annotations

import logging
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from airflow.providers.fab.www.auth import has_access_view

logger = logging.getLogger(__name__)

_plugin_view_guard = has_access_view()


def _resolve_user_identity(request: Request) -> str:
    """Resolve the current authenticated user's identifier from the FAB session cookie.

    FabAuthManager.get_user() needs a Flask app context (raises None otherwise), so we
    read the FAB user_id out of the session cookie and look it up directly via the
    SQLAlchemy session bound to the Flask app.
    """
    try:
        from flask import current_app
        from flask_login import current_user

        # current_user is a Flask-Login LocalProxy; only resolves inside a request.
        if current_user is not None and not getattr(current_user, "is_anonymous", True):
            return (
                getattr(current_user, "username", None)
                or getattr(current_user, "email", None)
                or getattr(current_user, "id", None)
                or "unknown"
            )
    except Exception:
        pass

    try:
        from airflow.providers.fab.auth_manager.security_manager.override import (
            FabAirflowSecurityManagerOverride,
        )

        sm = current_app.appbuilder.sm
        user_id = current_app.session.get("user_id") if hasattr(current_app, "session") else None
        if user_id and isinstance(sm, FabAirflowSecurityManagerOverride):
            user = sm.get_user_by_id(user_id)
            if user is not None:
                return user.username or user.email or str(user.id)
    except Exception as exc:
        logger.warning("Could not resolve user identity: %s", exc)

    return "unknown"


async def require_plugin_admin(request: Request) -> str:
    try:
        _plugin_view_guard(request)
    except Exception as exc:
        msg = str(exc).lower()
        if "unauthorized" in msg or "401" in msg or "credentials" in msg:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required"
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions"
        ) from exc
    return _resolve_user_identity(request)


RequirePluginAdmin = Annotated[str, Depends(require_plugin_admin)]

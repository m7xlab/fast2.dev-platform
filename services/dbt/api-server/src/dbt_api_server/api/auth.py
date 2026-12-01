"""HTTP Basic auth dependency.

Replaces the nginx sidecar that previously enforced auth via .htpasswd.
We do it in-process so:
- the Service can target :8585 directly (no port-forwarding hop)
- NetworkPolicy becomes the only ingress control, not "NetworkPolicy + nginx"
- auth failures return JSON, not nginx's HTML
"""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from dbt_api_server.config import Settings, get_settings

# `auto_error=False` so we can distinguish "no creds" from "bad creds" and
# emit the correct WWW-Authenticate challenge.
_security = HTTPBasic(auto_error=False)


def require_basic_auth(
    credentials: Annotated[HTTPBasicCredentials | None, Depends(_security)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """Validate Basic auth when enabled. Always returns None on success.

    When `settings.auth_enabled` is false (no `BASIC_AUTH_USER` configured),
    the dependency is a no-op. This is local-dev only and the health
    endpoints remain open even when auth is on.
    """
    if not settings.auth_enabled:
        return
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="authentication required",
            headers={"WWW-Authenticate": "Basic"},
        )
    # Constant-time comparison guards against timing attacks. Both sides
    # are bytes; the secrets module's compare_digest is the canonical
    # primitive for this.
    user_ok = secrets.compare_digest(
        credentials.username.encode(), settings.basic_auth_user.encode()
    )
    pass_ok = secrets.compare_digest(
        credentials.password.encode(),
        settings.basic_auth_password.get_secret_value().encode(),
    )
    if not (user_ok and pass_ok):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )

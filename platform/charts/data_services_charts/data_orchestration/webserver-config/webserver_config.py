"""Airflow webserver_config.py for Keycloak OIDC.

Mounted into the api-server pod at /opt/airflow/webserver_config.py via a ConfigMap
referenced from template_values.yaml -> apiServer.apiServerConfigConfigMapName.

Runtime config (OIDC_ISSUER_URL, CLIENT_ID, CLIENT_SECRET) is injected via env vars;
see apiServer.env and apiServer.extraEnvFrom in the helm values.

Keycloak requirement: the airflow OIDC client must have a "Realm role" protocol mapper
with "Add to userinfo: ON" so realm roles land in the top-level `roles` claim of /userinfo.
See docs/keycloak-oidc-setup.md for the full mapper configuration.
"""
import base64
import json
import logging
import os

import requests
from airflow.providers.fab.auth_manager.security_manager.override import FabAirflowSecurityManagerOverride
from flask_appbuilder.security.manager import AUTH_OAUTH

log = logging.getLogger(__name__)

PROVIDER_NAME = os.getenv("OIDC_PROVIDER_NAME", "Fast2.Dev-SSO")
OIDC_ISSUER = os.getenv("OIDC_ISSUER_URL")
if not OIDC_ISSUER:
    raise RuntimeError("OIDC_ISSUER_URL env var must be set")
OIDC_BASE_URL = f"{OIDC_ISSUER}/protocol/openid-connect"

AUTH_TYPE = AUTH_OAUTH
AUTH_USER_REGISTRATION = True
AUTH_ROLES_SYNC_AT_LOGIN = True
AUTH_USER_REGISTRATION_ROLE = "Viewer"
AUTH_ROLES_MAPPING = {
    "Admin": ["Admin"],
    "User": ["User"],
    "Viewer": ["Viewer"],
}
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
OIDC_COOKIE_SECURE = True
WTF_CSRF_ENABLED = True

OAUTH_PROVIDERS = [
    {
        "name": PROVIDER_NAME,
        "token_key": "access_token",
        "icon": "fa-sign-in",
        "remote_app": {
            "client_id": os.getenv("CLIENT_ID"),
            "client_secret": os.getenv("CLIENT_SECRET"),
            "api_base_url": OIDC_BASE_URL,
            "authorize_url": f"{OIDC_BASE_URL}/auth",
            "access_token_url": f"{OIDC_BASE_URL}/token",
            "server_metadata_url": f"{OIDC_ISSUER}/.well-known/openid-configuration",
            "request_token_url": None,
            "client_kwargs": {
                "scope": "openid email profile groups",
            },
        },
    }
]


def _access_token_realm_roles(access_token):
    """Realm roles from the access token Keycloak just issued to this client.

    Keycloak always puts realm roles in `realm_access.roles` of the access
    token, while the `roles` claim of /userinfo exists only when the realm has
    an extra mapper for it. The token comes straight from the token endpoint,
    so its payload is read without a second signature check.
    """
    try:
        payload = access_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (AttributeError, IndexError, ValueError, TypeError):
        return []
    return list((claims.get("realm_access") or {}).get("roles") or [])


class CustomSecurityManager(FabAirflowSecurityManagerOverride):
    """Read `roles` from /userinfo instead of FAB default `groups`.

    Keycloak exposes realm roles in /userinfo via a "Realm role" protocol mapper
    (Add to userinfo: ON). Without this subclass FAB defaults to `groups`, which
    only contains Keycloak group paths like `/Data Platform Services/...`, and
    AUTH_ROLES_MAPPING never matches.
    """

    AUTHORIZED_GROUP_PATHS = (
        "/Data Platform Services/Data_Orchestration",
        "Data_Orchestration",
    )

    def oauth_user_info(self, provider, response):
        if provider != PROVIDER_NAME:
            return {}
        access_token = response.get("access_token")
        if not access_token:
            return {}
        userinfo_resp = requests.get(
            f"{OIDC_BASE_URL}/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10,
        )
        userinfo_resp.raise_for_status()
        me = userinfo_resp.json()
        groups = me.get("groups", [])
        if (
            self.AUTHORIZED_GROUP_PATHS[0] not in groups
            and self.AUTHORIZED_GROUP_PATHS[1] not in groups
        ):
            log.warning(
                f"User {me.get('preferred_username')} not authorized. "
                f"Missing required group: {self.AUTHORIZED_GROUP_PATHS[0]}"
            )
            return {}
        username = me.get("preferred_username") or (me.get("email") or "").split("@")[0]
        return {
            "username": me.get("preferred_username"),
            "email": me.get("email"),
            "first_name": me.get("given_name") or username,
            "last_name": me.get("family_name") or username,
            "role_keys": sorted(set(me.get("roles") or []) | set(_access_token_realm_roles(access_token))),
        }


SECURITY_MANAGER_CLASS = CustomSecurityManager
"""Fast2.Dev auth manager for Airflow 3: FAB + Keycloak access-token exchange.

POST /auth/token with {"keycloak_token": "<Keycloak access token>"} returns an
Airflow JWT for the Keycloak user. The token must be signed by the realm
(JWKS), issued by OIDC_ISSUER_URL, unexpired, an access token (typ Bearer) and
issued to an allowed client (azp in CLIENT_ID + KEYCLOAK_TOKEN_EXCHANGE_CLIENTS).
The user is then resolved exactly like a browser OAuth login: the configured
security manager's oauth_user_info (userinfo + group gate + role keys) and
auth_user_oauth (registration + AUTH_ROLES_MAPPING sync).
Any other body falls back to the FAB username/password flow.

KeycloakMcpBearerMiddleware lets MCP clients (the data-mcp-hub) call the
Airflow MCP endpoint with the user's Keycloak access token directly: on the MCP
path a Keycloak bearer is exchanged in-process for the per-user Airflow JWT
(same validation and user resolution as POST /auth/token) and the Authorization
header is swapped before the request reaches the MCP app. Airflow-issued JWTs
pass through untouched.

Version: 1.1.0
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import threading
import time
from typing import Any

import jwt

log = logging.getLogger(__name__)

__version__ = "1.1.0"

TOKEN_BODY_KEY = "keycloak_token"
ALLOWED_ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512")
MAX_TOKEN_LENGTH = 16384
MCP_PATH_PREFIX = "/mcp"
MCP_TOKEN_CACHE_MAX = 2048
MCP_TOKEN_EXPIRY_MARGIN = 30


class KeycloakTokenError(Exception):
    """The Keycloak token was rejected."""


def _split_csv(value: str | None) -> list[str]:
    return [item.strip() for item in (value or "").split(",") if item.strip()]


class KeycloakTokenValidator:
    """Validates Keycloak access tokens against the realm JWKS."""

    def __init__(
        self,
        issuer: str,
        allowed_clients: list[str] | set[str],
        jwks_client: Any = None,
        leeway: int = 30,
        jwks_cache_seconds: int = 300,
    ):
        if not issuer:
            raise ValueError("issuer is required")
        self.issuer = issuer.rstrip("/")
        self.allowed_clients = {c for c in allowed_clients if c}
        if not self.allowed_clients:
            raise ValueError("at least one allowed client is required")
        self.leeway = leeway
        self._jwks_client = jwks_client or jwt.PyJWKClient(
            f"{self.issuer}/protocol/openid-connect/certs",
            cache_keys=True,
            lifespan=jwks_cache_seconds,
            timeout=10,
        )

    def validate(self, token: str) -> dict[str, Any]:
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
            raise KeycloakTokenError("malformed token")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise KeycloakTokenError("malformed token") from exc
        if header.get("alg") not in ALLOWED_ALGORITHMS:
            raise KeycloakTokenError("unsupported token algorithm")
        try:
            signing_key = self._jwks_client.get_signing_key_from_jwt(token)
        except jwt.PyJWTError as exc:
            raise KeycloakTokenError("unknown signing key") from exc
        try:
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=[header["alg"]],
                issuer=self.issuer,
                leeway=self.leeway,
                options={"require": ["exp", "iat", "iss", "sub"], "verify_aud": False},
            )
        except jwt.PyJWTError as exc:
            raise KeycloakTokenError(f"invalid token: {type(exc).__name__}") from exc

        if str(claims.get("typ", "")).lower() != "bearer":
            raise KeycloakTokenError("not an access token")
        if claims.get("azp") not in self.allowed_clients:
            raise KeycloakTokenError("token issued to a client that is not allowed")
        if not (claims.get("preferred_username") or claims.get("email")):
            raise KeycloakTokenError("token has no user identity")
        return claims


def validator_from_env(environ: dict[str, str] | None = None) -> KeycloakTokenValidator:
    env = os.environ if environ is None else environ
    allowed = set(_split_csv(env.get("KEYCLOAK_TOKEN_EXCHANGE_CLIENTS")))
    if env.get("CLIENT_ID"):
        allowed.add(env["CLIENT_ID"])
    return KeycloakTokenValidator(issuer=env.get("OIDC_ISSUER_URL", ""), allowed_clients=allowed)


def oauth_provider_name(app_config: dict[str, Any]) -> str | None:
    providers = app_config.get("OAUTH_PROVIDERS") or []
    if not providers:
        return None
    return providers[0].get("name")


def resolve_user(security_manager: Any, provider: str, token: str, claims: dict[str, Any]):
    """Map a validated Keycloak token to a FAB user the same way browser OAuth login does."""
    userinfo = security_manager.oauth_user_info(provider, {"access_token": token})
    if not userinfo:
        return None
    expected = claims.get("preferred_username") or claims.get("email")
    actual = userinfo.get("username") or userinfo.get("email")
    if actual != expected:
        log.warning("Keycloak token exchange rejected: userinfo identity does not match token")
        return None
    return security_manager.auth_user_oauth(userinfo, rotate_session_id=False)


try:
    from airflow.providers.fab.auth_manager.fab_auth_manager import FabAuthManager
except ImportError:
    FabAuthManager = None


if FabAuthManager is not None:

    class KeycloakFabAuthManager(FabAuthManager):
        """FabAuthManager whose /auth/token also accepts Keycloak access tokens."""

        _validator: KeycloakTokenValidator | None = None
        _validator_lock = threading.Lock()

        @classmethod
        def _get_validator(cls) -> KeycloakTokenValidator:
            with cls._validator_lock:
                if cls._validator is None:
                    cls._validator = validator_from_env()
                return cls._validator

        def create_token(self, headers: dict[str, str], body: dict[str, Any]):
            if not isinstance(body, dict) or TOKEN_BODY_KEY not in body:
                user = super().create_token(headers=headers, body=body)
                if user is None and isinstance(body, dict):
                    # FAB >= 3.11 issues password tokens only for AUTH_DB/AUTH_LDAP; the UI runs on
                    # OAuth, so platform service accounts (local password users) are checked here.
                    user = self.security_manager.auth_user_db(
                        body.get("username"), body.get("password"), rotate_session_id=False
                    )
                return user

            from flask import current_app

            token = body.get(TOKEN_BODY_KEY)
            try:
                claims = self._get_validator().validate(token)
            except (KeycloakTokenError, ValueError) as exc:
                log.warning("Keycloak token exchange rejected: %s", exc)
                return None

            provider = oauth_provider_name(current_app.config)
            if not provider:
                log.error("Keycloak token exchange: no OAUTH_PROVIDERS configured")
                return None
            return resolve_user(self.security_manager, provider, token, claims)


def unverified_claims(token: str) -> dict[str, Any]:
    try:
        claims = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError:
        return {}
    return claims if isinstance(claims, dict) else {}


def exchange_keycloak_token(token: str) -> str | None:
    """Mint the per-user Airflow JWT for a Keycloak access token, like POST /auth/token."""
    from airflow.providers.fab.auth_manager.api_fastapi.routes.login import _get_flask_app
    from airflow.providers.fab.auth_manager.api_fastapi.services.login import FABAuthManagerLogin

    from airflow import settings

    try:
        with _get_flask_app().app_context():
            return FABAuthManagerLogin.create_token(headers={}, body={TOKEN_BODY_KEY: token}).access_token
    except Exception as exc:  # noqa: BLE001
        log.warning("Keycloak MCP bearer rejected: %s", type(exc).__name__)
        return None
    finally:
        settings.Session.remove()


class KeycloakMcpBearerMiddleware:
    """ASGI middleware: swap a Keycloak bearer for the user's Airflow JWT on the MCP path."""

    def __init__(self, app: Any, issuer: str | None = None, path_prefix: str = MCP_PATH_PREFIX,
                 exchange: Any = None, clock: Any = time.time):
        self.app = app
        self.issuer = (issuer if issuer is not None else os.environ.get("OIDC_ISSUER_URL", "")).rstrip("/")
        self.path_prefix = path_prefix.rstrip("/")
        self._exchange = exchange or exchange_keycloak_token
        self._clock = clock
        self._cache: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def _is_mcp_path(self, path: str) -> bool:
        return path == self.path_prefix or path.startswith(self.path_prefix + "/")

    def _cached(self, key: str) -> str | None:
        with self._lock:
            entry = self._cache.get(key)
            if entry and entry[1] > self._clock():
                return entry[0]
            self._cache.pop(key, None)
        return None

    def _store(self, key: str, airflow_token: str, valid_until: float) -> None:
        with self._lock:
            if len(self._cache) >= MCP_TOKEN_CACHE_MAX:
                now = self._clock()
                for stale in [k for k, v in self._cache.items() if v[1] <= now]:
                    del self._cache[stale]
                if len(self._cache) >= MCP_TOKEN_CACHE_MAX:
                    self._cache.clear()
            self._cache[key] = (airflow_token, valid_until)

    async def _airflow_token(self, token: str, claims: dict[str, Any]) -> str | None:
        key = hashlib.sha256(token.encode()).hexdigest()
        cached = self._cached(key)
        if cached:
            return cached
        airflow_token = await asyncio.to_thread(self._exchange, token)
        if not airflow_token:
            return None
        try:
            keycloak_exp = float(claims.get("exp") or 0)
        except (TypeError, ValueError):
            keycloak_exp = 0.0
        valid_until = keycloak_exp - MCP_TOKEN_EXPIRY_MARGIN
        if valid_until > self._clock():
            self._store(key, airflow_token, valid_until)
        return airflow_token

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or not self.issuer or not self._is_mcp_path(scope.get("path", "")):
            await self.app(scope, receive, send)
            return
        headers = list(scope.get("headers") or [])
        auth = next((v for k, v in headers if k.lower() == b"authorization"), b"").decode("latin-1")
        if not auth.lower().startswith("bearer "):
            await self.app(scope, receive, send)
            return
        token = auth[7:].strip()
        claims = unverified_claims(token) if len(token) <= MAX_TOKEN_LENGTH else {}
        if str(claims.get("iss", "")).rstrip("/") != self.issuer:
            await self.app(scope, receive, send)
            return
        airflow_token = await self._airflow_token(token, claims)
        if not airflow_token:
            body = json.dumps({"detail": "Invalid Keycloak token"}).encode()
            await send({
                "type": "http.response.start",
                "status": 401,
                "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer"),
                            (b"content-length", str(len(body)).encode())],
            })
            await send({"type": "http.response.body", "body": body})
            return
        new_headers = [(k, v) for k, v in headers if k.lower() != b"authorization"]
        new_headers.append((b"authorization", b"Bearer " + airflow_token.encode()))
        await self.app({**scope, "headers": new_headers}, receive, send)

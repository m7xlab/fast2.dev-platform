"""Tests for the Airflow Keycloak token-exchange auth manager (fast2dev_auth.py).

Run with::

    cd platform
    python -m pytest tests/test_airflow_keycloak_auth.py -v

Requires PyJWT[crypto] and pytest; Airflow itself is not needed.
"""
from __future__ import annotations

import importlib.util
import time
from pathlib import Path
from unittest import mock

import pytest
import yaml

jwt = pytest.importorskip("jwt")
pytest.importorskip("cryptography")
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402

CONFIG_DIR = Path(__file__).resolve().parents[1] / "charts/data_services_charts/data_orchestration/webserver-config"
MODULE_PATH = CONFIG_DIR / "fast2dev_auth.py"

spec = importlib.util.spec_from_file_location("fast2dev_auth", MODULE_PATH)
fa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fa)

ISSUER = "https://login.example.test/realms/acme"
IDE_CLIENT = "ide-fast2dev-data-platform"
AIRFLOW_CLIENT = "airflow-client"

PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeJWKS:
    def __init__(self, key=PRIVATE_KEY, kid="k1"):
        self.key = key.public_key()
        self.kid = kid
        self.calls = 0

    def get_signing_key_from_jwt(self, token):
        self.calls += 1
        if jwt.get_unverified_header(token).get("kid") != self.kid:
            raise jwt.PyJWKClientError("Unable to find a signing key")
        return mock.Mock(key=self.key)


def make_token(key=PRIVATE_KEY, kid="k1", alg="RS256", **overrides):
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "sub": "user-1",
        "iat": now,
        "exp": now + 300,
        "typ": "Bearer",
        "azp": IDE_CLIENT,
        "preferred_username": "alice",
        "email": "alice@example.test",
    }
    for k, v in overrides.items():
        if v is None:
            claims.pop(k, None)
        else:
            claims[k] = v
    return jwt.encode(claims, key, algorithm=alg, headers={"kid": kid})


@pytest.fixture
def validator():
    return fa.KeycloakTokenValidator(ISSUER, {IDE_CLIENT, AIRFLOW_CLIENT}, jwks_client=FakeJWKS())


def test_valid_token(validator):
    claims = validator.validate(make_token())
    assert claims["preferred_username"] == "alice"


def test_airflow_client_token_allowed(validator):
    assert validator.validate(make_token(azp=AIRFLOW_CLIENT))["azp"] == AIRFLOW_CLIENT


@pytest.mark.parametrize(
    "token_kwargs",
    [
        {"key": OTHER_KEY},
        {"kid": "unknown"},
        {"iss": "https://login.example.test/realms/other"},
        {"exp": int(time.time()) - 120},
        {"exp": None},
        {"azp": "some-other-client"},
        {"azp": None},
        {"typ": "ID"},
        {"typ": "Refresh"},
        {"preferred_username": None, "email": None},
    ],
)
def test_rejected_tokens(validator, token_kwargs):
    with pytest.raises(fa.KeycloakTokenError):
        validator.validate(make_token(**token_kwargs))


def test_hs256_alg_confusion_rejected(validator):
    token = jwt.encode({"iss": ISSUER, "sub": "x", "typ": "Bearer", "azp": IDE_CLIENT}, "secret", algorithm="HS256")
    with pytest.raises(fa.KeycloakTokenError):
        validator.validate(token)


@pytest.mark.parametrize("token", ["", None, "not-a-jwt", "a" * (fa.MAX_TOKEN_LENGTH + 1)])
def test_malformed(validator, token):
    with pytest.raises(fa.KeycloakTokenError):
        validator.validate(token)


def test_validator_from_env_merges_clients():
    with mock.patch.object(fa.jwt, "PyJWKClient") as client:
        v = fa.validator_from_env(
            {"OIDC_ISSUER_URL": ISSUER + "/", "CLIENT_ID": AIRFLOW_CLIENT, "KEYCLOAK_TOKEN_EXCHANGE_CLIENTS": f" {IDE_CLIENT} ,"}
        )
    assert v.allowed_clients == {AIRFLOW_CLIENT, IDE_CLIENT}
    assert v.issuer == ISSUER
    client.assert_called_once()
    assert client.call_args.args[0] == f"{ISSUER}/protocol/openid-connect/certs"
    assert client.call_args.kwargs["cache_keys"] is True


def test_validator_requires_config():
    with pytest.raises(ValueError):
        fa.validator_from_env({"OIDC_ISSUER_URL": ISSUER})
    with pytest.raises(ValueError):
        fa.validator_from_env({"CLIENT_ID": AIRFLOW_CLIENT})


def test_provider_name():
    assert fa.oauth_provider_name({"OAUTH_PROVIDERS": [{"name": "Fast2.Dev-SSO"}]}) == "Fast2.Dev-SSO"
    assert fa.oauth_provider_name({}) is None


def test_resolve_user_uses_oauth_login_path():
    sm = mock.Mock()
    sm.oauth_user_info.return_value = {"username": "alice", "email": "alice@example.test", "role_keys": ["User"]}
    sm.auth_user_oauth.return_value = "USER"
    assert fa.resolve_user(sm, "Fast2.Dev-SSO", "tok", {"preferred_username": "alice"}) == "USER"
    sm.oauth_user_info.assert_called_once_with("Fast2.Dev-SSO", {"access_token": "tok"})
    sm.auth_user_oauth.assert_called_once_with(sm.oauth_user_info.return_value, rotate_session_id=False)


def test_resolve_user_denied_by_group_gate():
    sm = mock.Mock()
    sm.oauth_user_info.return_value = {}
    assert fa.resolve_user(sm, "p", "tok", {"preferred_username": "alice"}) is None
    sm.auth_user_oauth.assert_not_called()


def test_resolve_user_identity_mismatch():
    sm = mock.Mock()
    sm.oauth_user_info.return_value = {"username": "mallory"}
    assert fa.resolve_user(sm, "p", "tok", {"preferred_username": "alice"}) is None
    sm.auth_user_oauth.assert_not_called()


def test_configmap_embeds_current_module():
    cm = yaml.safe_load((CONFIG_DIR / "configmap.yaml").read_text())
    assert cm["data"]["fast2dev_auth.py"] == MODULE_PATH.read_text()
    assert cm["data"]["fast2dev_mcp_plugin.py"] == (CONFIG_DIR / "fast2dev_mcp_plugin.py").read_text()


def _mcp_middleware(exchange):
    return fa.KeycloakMcpBearerMiddleware(app=None, issuer=ISSUER, exchange=exchange)


def test_mcp_middleware_swaps_keycloak_bearer_and_caches():
    calls = []

    def exchange(token):
        calls.append(token)
        return "airflow-jwt"

    mw = _mcp_middleware(exchange)

    async def app(scope, receive, send):
        app.headers = dict(scope["headers"])

    mw.app = app
    token = make_token()
    import asyncio

    for _ in range(2):
        asyncio.run(mw({"type": "http", "path": "/mcp/v1/", "headers": [(b"authorization", f"Bearer {token}".encode())]}, None, None))
        assert app.headers[b"authorization"] == b"Bearer airflow-jwt"
    assert calls == [token]


def test_mcp_middleware_ignores_other_paths_and_foreign_tokens():
    exchange = mock.Mock(return_value="airflow-jwt")
    mw = _mcp_middleware(exchange)

    async def app(scope, receive, send):
        app.headers = dict(scope["headers"])

    mw.app = app
    import asyncio

    token = make_token()
    asyncio.run(mw({"type": "http", "path": "/api/v2/dags", "headers": [(b"authorization", f"Bearer {token}".encode())]}, None, None))
    assert app.headers[b"authorization"] == f"Bearer {token}".encode()
    foreign = make_token(iss="https://airflow.example")
    asyncio.run(mw({"type": "http", "path": "/mcp/v1/", "headers": [(b"authorization", f"Bearer {foreign}".encode())]}, None, None))
    assert app.headers[b"authorization"] == f"Bearer {foreign}".encode()
    asyncio.run(mw({"type": "http", "path": "/mcp/v1/", "headers": [(b"authorization", b"Bearer not-a-jwt")]}, None, None))
    assert app.headers[b"authorization"] == b"Bearer not-a-jwt"
    exchange.assert_not_called()


def test_mcp_middleware_rejects_failed_exchange():
    mw = _mcp_middleware(lambda token: None)
    reached = []

    async def app(scope, receive, send):
        reached.append(True)

    mw.app = app
    sent = []

    async def send(message):
        sent.append(message)

    import asyncio

    asyncio.run(mw({"type": "http", "path": "/mcp/v1/", "headers": [(b"authorization", f"Bearer {make_token()}".encode())]}, None, send))
    assert not reached
    assert sent[0]["status"] == 401


def _load_with_stub_fab():
    import sys
    import types

    class StubFab:
        def create_token(self, headers, body):
            return ("basic", body)

    names = ["airflow", "airflow.providers", "airflow.providers.fab", "airflow.providers.fab.auth_manager",
             "airflow.providers.fab.auth_manager.fab_auth_manager", "flask"]
    stubs = {n: types.ModuleType(n) for n in names}
    stubs["airflow.providers.fab.auth_manager.fab_auth_manager"].FabAuthManager = StubFab
    stubs["flask"].current_app = mock.Mock(config={"OAUTH_PROVIDERS": [{"name": "Fast2.Dev-SSO"}]})
    with mock.patch.dict(sys.modules, stubs):
        s = importlib.util.spec_from_file_location("fast2dev_auth_stubbed", MODULE_PATH)
        m = importlib.util.module_from_spec(s)
        s.loader.exec_module(m)
        yield m


@pytest.fixture
def stubbed():
    yield from _load_with_stub_fab()


def test_auth_manager_falls_back_to_basic(stubbed):
    am = stubbed.KeycloakFabAuthManager()
    assert am.create_token({}, {"username": "u", "password": "p"})[0] == "basic"


def test_auth_manager_password_token_for_local_users_under_oauth(stubbed):
    stubbed.FabAuthManager.create_token = lambda self, headers, body: None
    am = stubbed.KeycloakFabAuthManager()
    sm = mock.Mock()
    sm.auth_user_db.side_effect = lambda u, p, rotate_session_id: "SVC" if (u, p) == ("svc", "pw") else None
    with mock.patch.object(stubbed.KeycloakFabAuthManager, "security_manager", sm, create=True):
        assert am.create_token({}, {"username": "svc", "password": "pw"}) == "SVC"
        assert am.create_token({}, {"username": "svc", "password": "wrong"}) is None


def test_auth_manager_keycloak_path(stubbed):
    stubbed.KeycloakFabAuthManager._validator = stubbed.KeycloakTokenValidator(ISSUER, {IDE_CLIENT}, jwks_client=FakeJWKS())
    am = stubbed.KeycloakFabAuthManager()
    sm = mock.Mock()
    sm.oauth_user_info.return_value = {"username": "alice"}
    sm.auth_user_oauth.return_value = "USER"
    with mock.patch.object(stubbed.KeycloakFabAuthManager, "security_manager", sm, create=True):
        assert am.create_token({}, {"keycloak_token": make_token()}) == "USER"
        assert am.create_token({}, {"keycloak_token": make_token(azp="other")}) is None
    stubbed.KeycloakFabAuthManager._validator = None

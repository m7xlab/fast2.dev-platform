#!/bin/sh
# Prints {"Authorization": "Bearer <Airflow JWT>"} for the Airflow MCP server.
# The user's Keycloak access token comes from JupyterHub auth_state (hub refreshes it),
# is exchanged at AIRFLOW_MCP_TOKEN_URL for an Airflow JWT carrying the user's own roles,
# and the JWT is cached (0600) until shortly before it expires.
umask 077
exec python3 - <<'PY'
import base64, json, os, sys, time, urllib.parse, urllib.request

MARGIN = 60
MAX_AGE = int(os.environ.get("AIRFLOW_MCP_TOKEN_MAX_AGE", "3600"))
cache_dir = os.path.join(os.path.expanduser("~"), ".cache", "fast2dev")
cache = os.path.join(cache_dir, "airflow_mcp_token.json")


def fail(msg):
    sys.stderr.write(f"airflow_mcp_headers: {msg}\n")
    sys.exit(1)


def emit(token):
    print(json.dumps({"Authorization": "Bearer " + token}))
    sys.exit(0)


def jwt_exp(token):
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return int(json.loads(base64.urlsafe_b64decode(payload)).get("exp", 0))
    except (IndexError, ValueError, TypeError):
        return 0


def request(url, headers=None, data=None):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


try:
    with open(cache) as f:
        cached = json.load(f)
    if cached.get("valid_until", 0) - MARGIN > time.time() and cached.get("access_token"):
        emit(cached["access_token"])
except (OSError, ValueError):
    pass

token_url = os.environ.get("AIRFLOW_MCP_TOKEN_URL", "")
hub_api = os.environ.get("JUPYTERHUB_API_URL", "")
hub_token = os.environ.get("JUPYTERHUB_API_TOKEN", "")
hub_user = os.environ.get("JUPYTERHUB_USER", "")
if not (token_url and hub_api and hub_token and hub_user):
    fail("AIRFLOW_MCP_TOKEN_URL, JUPYTERHUB_API_URL, JUPYTERHUB_API_TOKEN and JUPYTERHUB_USER must be set")

try:
    me = request(hub_api.rstrip("/") + "/users/" + urllib.parse.quote(hub_user, safe=""), {"Authorization": "token " + hub_token})
except Exception as e:
    fail(f"JupyterHub user lookup failed: {type(e).__name__}")
keycloak_token = ((me or {}).get("auth_state") or {}).get("access_token")
if not keycloak_token:
    fail("no Keycloak access token in JupyterHub auth_state; restart your server or log in again")

try:
    resp = request(
        token_url,
        {"Content-Type": "application/json"},
        json.dumps({"keycloak_token": keycloak_token}).encode(),
    )
except Exception as e:
    fail(f"Airflow token exchange failed: {getattr(e, 'code', type(e).__name__)}")
airflow_token = resp.get("access_token")
if not airflow_token:
    fail("Airflow token exchange returned no token")

valid_until = min(jwt_exp(airflow_token) or time.time() + MARGIN * 2, time.time() + MAX_AGE)
try:
    os.makedirs(cache_dir, mode=0o700, exist_ok=True)
    tmp = cache + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"access_token": airflow_token, "valid_until": valid_until}, f)
    os.replace(tmp, cache)
except OSError:
    pass
emit(airflow_token)
PY

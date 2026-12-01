#!/bin/sh
# Prints {"Authorization": "Bearer <Keycloak access token>"} for the data-mcp-hub.
# The user's Keycloak access token comes from JupyterHub auth_state (the hub refreshes it)
# and is cached (0600) until shortly before it expires.
umask 077
exec python3 - <<'PY'
import base64, json, os, sys, time, urllib.error, urllib.parse, urllib.request

MARGIN = 60
cache_dir = os.path.join(os.path.expanduser("~"), ".cache", "fast2dev")
cache = os.path.join(cache_dir, "mcp_hub_token.json")


def fail(msg):
    sys.stderr.write(f"mcp_hub_headers: {msg}\n")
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


try:
    with open(cache) as f:
        cached = json.load(f)
    if cached.get("valid_until", 0) - MARGIN > time.time() and cached.get("access_token"):
        emit(cached["access_token"])
except (OSError, ValueError):
    pass

hub_api = os.environ.get("JUPYTERHUB_API_URL", "")
hub_token = os.environ.get("JUPYTERHUB_API_TOKEN", "")
hub_user = os.environ.get("JUPYTERHUB_USER", "")
if not (hub_api and hub_token and hub_user):
    fail("JUPYTERHUB_API_URL, JUPYTERHUB_API_TOKEN and JUPYTERHUB_USER must be set")

try:
    req = urllib.request.Request(
        hub_api.rstrip("/") + "/users/" + urllib.parse.quote(hub_user, safe=""),
        headers={"Authorization": "token " + hub_token},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        me = json.load(resp)
except urllib.error.HTTPError as e:
    if e.code in (401, 403):
        fail("platform sign-in expired; open /hub/home of the workspace in the browser, sign in, then reconnect with /mcp")
    fail(f"JupyterHub user lookup failed: HTTP {e.code}")
except Exception as e:
    fail(f"JupyterHub user lookup failed: {type(e).__name__}")
token = ((me or {}).get("auth_state") or {}).get("access_token")
if not token:
    fail("no Keycloak access token in JupyterHub auth_state; restart your server or log in again")

valid_until = jwt_exp(token)
if valid_until - MARGIN > time.time():
    try:
        os.makedirs(cache_dir, mode=0o700, exist_ok=True)
        tmp = cache + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"access_token": token, "valid_until": valid_until}, f)
        os.replace(tmp, cache)
    except OSError:
        pass
emit(token)
PY

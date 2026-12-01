#!/bin/sh

export PATH="$HOME/.local/bin:$PATH"

if ! command -v agy >/dev/null 2>&1; then
    echo "Installing Antigravity CLI..."
    curl -fsSL https://antigravity.google/cli/install.sh | bash -s -- --dir "$HOME/.local/bin" >/dev/null 2>&1 || echo "Warning: Failed to install Antigravity CLI"
fi

python3 - <<'PY'
import json, os, re, shutil, sys

HUB = "data-mcp-hub"
OLD_HUBS = ("fast2dev-mcp-hub",)
LEGACY = ("superset", "airflow", "airbyte")
path = os.path.expanduser("~/.claude.json")
try:
    with open(path) as f:
        data = json.load(f)
except (FileNotFoundError, ValueError):
    data = {}
servers = data.setdefault("mcpServers", {})


def log(msg):
    sys.stderr.write(f"[ai-tools] {msg}\n")


def platform_managed(entry):
    return isinstance(entry, dict) and "/usr/init/" in (str(entry.get("headersHelper", "")) + str(entry.get("command", "")))


def git_host(repo_url):
    m = re.match(r"^(?:[a-z+]+://)?(?:[^@/]+@)?([^:/]+)", repo_url or "")
    return m.group(1).lower() if m else ""


def git_entry(provider, host):
    if provider == "github":
        if host in ("", "github.com"):
            return {"type": "http", "url": "https://api.githubcopilot.com/mcp/"}
        log(f"GitHub Enterprise Server ({host}) has no hosted MCP endpoint; git MCP not configured")
    elif provider == "gitlab":
        return {"type": "http", "url": f"https://{host or 'gitlab.com'}/api/v4/mcp"}
    elif provider == "bitbucket":
        if host in ("", "bitbucket.org"):
            return {"type": "http", "url": "https://mcp.atlassian.com/v1/mcp"}
        log(f"Bitbucket Data Center ({host}) has no official MCP server; git MCP not configured")
    elif provider == "gitea":
        if host and shutil.which("gitea-mcp"):
            return {"type": "stdio", "command": "gitea-mcp", "args": ["-t", "stdio", "--host", f"https://{host}"], "env": {}}
        log("gitea-mcp binary is not in this image; Gitea MCP not configured")
    return None


hub_url = os.environ.get("MCP_HUB_URL", "")
if hub_url:
    servers[HUB] = {"type": "http", "url": hub_url, "headersHelper": "/usr/init/mcp_hub_headers.sh"}
    for name in LEGACY + OLD_HUBS:
        servers.pop(name, None)
    for project in (data.get("projects") or {}).values():
        scoped = project.get("mcpServers") if isinstance(project, dict) else None
        if isinstance(scoped, dict):
            for name in LEGACY + OLD_HUBS:
                if platform_managed(scoped.get(name)):
                    scoped.pop(name)
            if scoped.get(HUB, {}).get("url") == hub_url and "headersHelper" not in scoped[HUB]:
                scoped.pop(HUB)
                log("removed a project-level data-mcp-hub entry that hid the automatic sign-in")
else:
    for name in (HUB,) + OLD_HUBS:
        servers.pop(name, None)
    url = os.environ.get("SUPERSET_MCP_URL", "")
    if url:
        servers["superset"] = {"type": "http", "url": url, "headersHelper": "/usr/init/superset_mcp_headers.sh"}
    else:
        servers.pop("superset", None)
    airflow_url = os.environ.get("AIRFLOW_MCP_URL", "")
    if airflow_url:
        servers["airflow"] = {"type": "http", "url": airflow_url, "headersHelper": "/usr/init/airflow_mcp_headers.sh"}
    else:
        servers.pop("airflow", None)
    if platform_managed(servers.get("airbyte")):
        servers.pop("airbyte")
        log("Airbyte MCP is served through the data-mcp-hub only; removed the local stdio entry")

provider = os.environ.get("MCP_GIT_PROVIDER", "").lower()
provider = "gitlab" if provider == "fast2dev" else provider
if provider and provider not in servers:
    entry = git_entry(provider, git_host(os.environ.get("GIT_REPO_URL", "")))
    if entry:
        servers[provider] = entry

with open(path, "w") as f:
    json.dump(data, f, indent=2)
PY

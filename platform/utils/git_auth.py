"""Token authentication for the installer's own git commands.

The token reaches git only through the environment of the command that needs it
(GIT_CONFIG_COUNT/KEY/VALUE). Nothing is written to the operator's ~/.gitconfig,
~/.git-credentials, ~/.ssh or credential store, and remote URLs never contain it.
"""
from __future__ import annotations

import base64
import os
from urllib.parse import urlsplit, urlunsplit

TOKEN_USERNAMES = {
    "github": "x-access-token",
    "gitlab": "oauth2",
    "gitea": "oauth2",
    "bitbucket": "x-token-auth",
}


def detect_provider(repo_url: str) -> str | None:
    host = (urlsplit(https_url(repo_url)).hostname or "").lower()
    for provider in TOKEN_USERNAMES:
        if provider in host:
            return provider
    return None


def token_username(provider: str | None) -> str:
    return TOKEN_USERNAMES.get((provider or "").lower(), "oauth2")


def https_url(url: str) -> str:
    """Return the HTTPS form of a repository URL without any credentials in it."""
    if url.startswith("git@"):
        host, _, path = url[len("git@"):].partition(":")
        url = f"https://{host}/{path}"
    elif url.startswith("ssh://"):
        parts = urlsplit(url)
        url = f"https://{parts.hostname}{parts.path}"
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, parts.query, parts.fragment))


def token_env(repo_url: str, token: str, provider: str | None, base: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for one git command that authenticates to repo_url with token."""
    env = dict(os.environ if base is None else base)
    parts = urlsplit(https_url(repo_url))
    if parts.scheme != "https":
        raise ValueError(f"Refusing to send an access token to a non-HTTPS remote: {parts.netloc}")
    origin = f"{parts.scheme}://{parts.netloc}/"
    basic = base64.b64encode(f"{token_username(provider)}:{token}".encode()).decode()
    entries = [
        ("credential.helper", ""),
        (f"http.{origin}.extraHeader", f"Authorization: Basic {basic}"),
    ]
    start = int(env.get("GIT_CONFIG_COUNT", "0") or 0)
    for offset, (key, value) in enumerate(entries):
        env[f"GIT_CONFIG_KEY_{start + offset}"] = key
        env[f"GIT_CONFIG_VALUE_{start + offset}"] = value
    env["GIT_CONFIG_COUNT"] = str(start + len(entries))
    env["GIT_TERMINAL_PROMPT"] = "0"
    for key in [k for k in env if k.startswith("GIT_TRACE") or k == "GIT_CURL_VERBOSE"]:
        del env[key]
    return env


def redact(text: str, *secrets: str | None) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text

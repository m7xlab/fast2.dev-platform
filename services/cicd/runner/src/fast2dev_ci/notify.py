"""Exit-handler summary of a pipeline run."""
from __future__ import annotations

import json
import os

from .util import error, ok, print_table, section, skip


def ui_url(url: str) -> str:
    """Join a relative path with ``ARGO_UI_URL`` (Argo args cannot expand env vars)."""
    url = (url or "").strip()
    if not url or url.startswith("http://") or url.startswith("https://"):
        return url
    base = os.environ.get("ARGO_UI_URL", "").rstrip("/")
    if not base:
        return url
    return f"{base}{url if url.startswith('/') else '/' + url}"


def summarize(status: str, failures_json: str, url: str) -> bool:
    """Print the run summary; return True when the run succeeded."""
    try:
        failures = json.loads(failures_json) if failures_json and failures_json.strip().startswith("[") else []
    except ValueError:
        failures = []
    section(f"Pipeline  ·  {status}")
    link = ui_url(url)
    if link:
        ok(f"Argo UI  {link}")
    if status == "Succeeded":
        ok("every step finished cleanly")
        return True
    if not failures:
        error(f"pipeline {status}")
        return False
    error(f"{len(failures)} step(s) failed")
    print_table(
        ("step", "message"),
        [
            (node.get("displayName") or "unknown", (node.get("message") or "").strip() or "failed")
            for node in failures
        ],
    )
    return False

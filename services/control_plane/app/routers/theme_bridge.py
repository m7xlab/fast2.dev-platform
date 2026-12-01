"""Theme bridge for embedded apps that keep their theme in browser storage.

Airbyte and DataHub read their light/dark choice from ``localStorage`` and
StackGres from its ``sgTheme`` cookie, each on its own origin, and never look
at the system theme again. The control
plane cannot write another origin's storage, so the ingress routes
``/_f2d/theme-bridge`` on each of those hostnames to this page. The SPA
loads it in a hidden iframe before the app itself; the page writes the
app's theme key and reports back to the parent window.
"""
from __future__ import annotations

import json
import secrets
from urllib.parse import urlsplit

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.config import settings

router = APIRouter(tags=["theme-bridge"])

BRIDGE_PATH = "/_f2d/theme-bridge"

THEME_STORAGE: dict[str, dict[str, str]] = {
    "airbyte": {
        "store": "local",
        "key": "airbyteTheme",
        "dark": json.dumps("airbyteThemeDark"),
        "light": json.dumps("airbyteThemeLight"),
    },
    "datahub": {
        "store": "local",
        "key": "isDarkModeEnabled",
        "dark": "true",
        "light": "false",
    },
    "stackgres": {
        "store": "cookie",
        "key": "sgTheme",
        "dark": "dark",
        "light": "light",
    },
}

COOKIE_ATTRIBUTES = "; Path=/; expires=Fri, 31 Dec 9999 23:59:59 GMT; SameSite=Strict; Secure"

_SCRIPT = """
(function () {
  var apps = %(apps)s;
  var parentOrigin = %(parent_origin)s;
  var cookieAttributes = %(cookie_attributes)s;
  function readCookie(key) {
    var parts = document.cookie ? document.cookie.split("; ") : [];
    for (var i = 0; i < parts.length; i++) {
      var eq = parts[i].indexOf("=");
      if (eq > 0 && parts[i].slice(0, eq) === key) return decodeURIComponent(parts[i].slice(eq + 1));
    }
    return null;
  }
  var query = new URLSearchParams(window.location.search);
  var name = query.get("app");
  var mode = query.get("mode");
  var app = Object.prototype.hasOwnProperty.call(apps, name) ? apps[name] : null;
  var ok = false;
  var changed = false;
  if (app && (mode === "dark" || mode === "light")) {
    try {
      var wanted = app[mode];
      if (app.store === "cookie") {
        changed = readCookie(app.key) !== wanted;
        if (changed) document.cookie = app.key + "=" + encodeURIComponent(wanted) + cookieAttributes;
        ok = readCookie(app.key) === wanted;
      } else {
        changed = window.localStorage.getItem(app.key) !== wanted;
        if (changed) window.localStorage.setItem(app.key, wanted);
        ok = true;
      }
    } catch (e) {
      ok = false;
    }
  }
  if (window.parent !== window) {
    window.parent.postMessage(
      { type: "f2d-theme-bridge", app: name, mode: mode, ok: ok, changed: changed },
      parentOrigin
    );
  }
})();
"""


def _parent_origin() -> str:
    parts = urlsplit(settings.public_base_url)
    return f"{parts.scheme}://{parts.netloc}"


@router.get(BRIDGE_PATH, include_in_schema=False)
async def theme_bridge() -> HTMLResponse:
    origin = _parent_origin()
    nonce = secrets.token_urlsafe(16)
    script = _SCRIPT % {
        "apps": json.dumps(THEME_STORAGE),
        "parent_origin": json.dumps(origin),
        "cookie_attributes": json.dumps(COOKIE_ATTRIBUTES),
    }
    html = (
        "<!doctype html><html><head><meta charset=\"utf-8\"><title>theme</title></head>"
        f"<body><script nonce=\"{nonce}\">{script}</script></body></html>"
    )
    return HTMLResponse(
        html,
        headers={
            "Content-Security-Policy": (
                f"default-src 'none'; script-src 'nonce-{nonce}'; frame-ancestors {origin}"
            ),
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        },
    )

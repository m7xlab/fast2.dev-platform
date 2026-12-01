"""fast2.dev design-system theme for generated f2dc site pages.

Mirrors the token kit in ``app/services/shared/theme.py`` (which itself mirrors
``frontend/src/styles/globals.css``) so the generated catalog pages look like
one product with the SPA: same Mist-light / Mist-dark surfaces, the fast2.dev
accent, and the graph tokens (``--graph-source`` / ``--graph-seed`` /
``--graph-model`` / ``--chart-line`` / ``--chart-markarea``) that
``tailwind.config.cjs`` maps to ``bg-graph-source`` etc.

Self-contained on purpose: the governance site generators are staged into the
image at ``/app/governance`` and must be importable without the FastAPI app.
"""

from __future__ import annotations

from html import escape
from typing import Optional, Sequence

F2DC_BRAND_SUBTITLE = "data catalog"

TOKENS_LIGHT: dict[str, str] = {
    "bg":           "#FAFAF9",
    "bg-elev":      "#FFFFFF",
    "fg":           "#1A1B1E",
    "fg-muted":     "#6B7280",
    "accent":       "#FF7A45",   # fast2.dev orange
    "accent-soft":  "#FFE5D6",
    "ok":           "#15803D",
    "warn":         "#B45309",
    "err":          "#B91C1C",
    "info":         "#1D4ED8",
    "border":       "#E5E7EB",
    "border-soft":  "#F1F2F4",
    "code-bg":      "#F4F4F2",
    "shadow":       "0 1px 2px rgba(15, 23, 42, 0.04), 0 4px 12px rgba(15, 23, 42, 0.04)",
    "radius":       "12px",
    # graph tokens (globals.css Mist-light)
    "graph-source": "#3A7A4F",
    "graph-seed":   "#3A6FB2",
    "graph-model":  "#7A3A8A",
    "chart-line":   "#3A6FB2",
    "chart-markarea": "rgba(58, 111, 178, 0.18)",
}

TOKENS_DARK: dict[str, str] = {
    "bg":           "#0E0F12",
    "bg-elev":      "#15171B",
    "fg":           "#F4F4F5",
    "fg-muted":     "#A1A1AA",
    "accent":       "#FF7A45",
    "accent-soft":  "#3A1F11",
    "ok":           "#22C55E",
    "warn":         "#F59E0B",
    "err":          "#EF4444",
    "info":         "#60A5FA",
    "border":       "#26272B",
    "border-soft":  "#1B1D22",
    "code-bg":      "#1B1D22",
    "shadow":       "0 1px 2px rgba(0, 0, 0, 0.3), 0 4px 12px rgba(0, 0, 0, 0.3)",
    "radius":       "12px",
    "graph-source": "#A8C28F",
    "graph-seed":   "#3A6FB2",
    "graph-model":  "#7A3A8A",
    "chart-line":   "#3A6FB2",
    "chart-markarea": "rgba(58, 111, 178, 0.18)",
}


def _css_block() -> str:
    """CSS custom properties for both themes (``[data-theme="dark"]`` flips)."""
    light = "\n".join(f"      --f2-{k}: {v};" for k, v in TOKENS_LIGHT.items())
    dark = "\n".join(f"      --f2-{k}: {v};" for k, v in TOKENS_DARK.items())
    return (
        "    :root {\n"
        f"{light}\n"
        "    }\n"
        '    [data-theme="dark"] {\n'
        f"{dark}\n"
        "    }"
    )


_BASE_CSS = """
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; }
  body {
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto,
      'Helvetica Neue', Arial, sans-serif;
    font-size: 14px; line-height: 1.5;
    color: var(--f2-fg); background: var(--f2-bg);
    -webkit-font-smoothing: antialiased;
  }
  a { color: var(--f2-accent); text-decoration: none; }
  a:hover { text-decoration: underline; }
  code, pre, .f2-mono {
    font-family: 'JetBrains Mono', ui-monospace, 'SF Mono', Menlo, Consolas, monospace;
    font-size: 12.5px;
  }
  .f2-shell { max-width: 1180px; margin: 0 auto; padding: 28px 28px 64px; }
  .f2-header { display: flex; align-items: center; justify-content: space-between;
               gap: 16px; margin-bottom: 18px; flex-wrap: wrap; }
  .f2-brand { display: inline-flex; align-items: center; gap: 10px; }
  .f2-brand-mark {
    width: 28px; height: 28px; border-radius: 8px;
    background: linear-gradient(135deg, var(--f2-accent), #C2410C);
    color: #fff; display: grid; place-items: center;
    font-weight: 700; font-size: 14px; letter-spacing: -0.5px;
  }
  .f2-brand-name { font-weight: 600; font-size: 14px; letter-spacing: -0.1px; }
  .f2-brand-sub  { color: var(--f2-fg-muted); font-size: 12px; margin-left: 4px; }
  .f2-nav { display: flex; gap: 4px; flex-wrap: wrap; margin-bottom: 22px; }
  .f2-nav a {
    padding: 6px 12px; border-radius: 8px; font-size: 12.5px; font-weight: 500;
    color: var(--f2-fg); background: var(--f2-border-soft);
  }
  .f2-nav a:hover { text-decoration: none; filter: brightness(1.05); }
  .f2-nav a.active { background: var(--f2-accent); color: #fff; }
  .f2-card {
    background: var(--f2-bg-elev); border: 1px solid var(--f2-border);
    border-radius: var(--f2-radius); box-shadow: var(--f2-shadow);
    padding: 20px 22px; margin-bottom: 16px;
  }
  .f2-card h2 { margin: 0 0 6px; font-size: 15px; font-weight: 600; letter-spacing: -0.1px; }
  .f2-card .f2-sub { color: var(--f2-fg-muted); font-size: 12px; margin-bottom: 12px; }
  .f2-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
             gap: 12px; }
  .f2-pill {
    display: inline-flex; align-items: center; gap: 6px;
    padding: 3px 10px; border-radius: 999px; font-size: 11.5px; font-weight: 500;
    background: var(--f2-border-soft); color: var(--f2-fg);
    text-transform: lowercase; letter-spacing: 0.4px;
  }
  .f2-pill.ok    { background: rgba(21, 128, 61, 0.12);  color: var(--f2-ok); }
  .f2-pill.warn  { background: rgba(180, 83, 9, 0.12);   color: var(--f2-warn); }
  .f2-pill.err   { background: rgba(185, 28, 28, 0.12);  color: var(--f2-err); }
  .f2-pill.info  { background: rgba(29, 78, 216, 0.12);  color: var(--f2-info); }
  .f2-pill.neutral { background: var(--f2-border-soft);  color: var(--f2-fg-muted); }
  .f2-stat dt { color: var(--f2-fg-muted); font-size: 11px;
                text-transform: uppercase; letter-spacing: 0.5px; margin: 0; }
  .f2-stat dd { margin: 4px 0 0; font-size: 20px; font-weight: 600;
                font-variant-numeric: tabular-nums; }
  .f2-row { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
  .f2-row .f2-spacer { flex: 1; }
  .f2-mono { background: var(--f2-code-bg); padding: 1px 6px; border-radius: 6px; }
  .f2-muted { color: var(--f2-fg-muted); }
  .f2-empty {
    border: 1px dashed var(--f2-border); border-radius: var(--f2-radius);
    padding: 28px; text-align: center; color: var(--f2-fg-muted);
  }
  .f2-empty h3 { color: var(--f2-fg); margin: 0 0 6px; font-size: 14px; }
  .f2-table { width: 100%; border-collapse: collapse; }
  .f2-table th, .f2-table td { padding: 8px 10px; text-align: left;
                               border-bottom: 1px solid var(--f2-border-soft);
                               font-size: 12.5px; vertical-align: top; }
  .f2-table th { color: var(--f2-fg-muted); font-weight: 500;
                 text-transform: uppercase; letter-spacing: 0.4px; font-size: 11px; }
  .f2-table tr:hover td { background: var(--f2-border-soft); }
  details.f2-details summary { color: var(--f2-fg-muted); cursor: pointer; }
  details.f2-details[open] summary { color: var(--f2-fg); margin-bottom: 6px; }
  pre.f2-pre { background: var(--f2-code-bg); padding: 12px; border-radius: 8px;
               overflow: auto; max-height: 420px; white-space: pre-wrap; }
  .f2-search {
    width: 100%; max-width: 360px; padding: 7px 12px; border-radius: 8px;
    border: 1px solid var(--f2-border); background: var(--f2-bg-elev);
    color: var(--f2-fg); font-size: 12.5px;
  }
  .f2-scroll { overflow: auto; border: 1px solid var(--f2-border-soft);
               border-radius: var(--f2-radius); background: var(--f2-bg-elev); }
  svg.f2-dag { display: block; min-width: 640px; }
  .f2-dag-node { fill: var(--f2-bg-elev); }
  .f2-dag-label { fill: var(--f2-fg); font-size: 11.5px;
                  font-family: 'JetBrains Mono', ui-monospace, monospace; }
  .f2-dag-title { fill: var(--f2-fg); font-size: 12px; font-weight: 600; }
  .f2-dag-type  { fill: var(--f2-fg-muted); font-size: 10px; }
  .f2-dag-flag  { fill: var(--f2-accent); font-size: 10px; font-weight: 700; }
  .f2-dag-edge-label { fill: var(--f2-fg-muted); font-size: 10px; }
  .f2-colgrid { display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
                gap: 12px; }
  .f2-chip { display: inline-block; padding: 1px 8px; margin: 0 4px 4px 0;
             border-radius: 999px; background: var(--f2-border-soft);
             color: var(--f2-fg-muted); font-size: 11px; }
  .f2-theme-btn {
    padding: 5px 10px; border-radius: 8px; font-size: 12px; cursor: pointer;
    border: 1px solid var(--f2-border); background: var(--f2-bg-elev);
    color: var(--f2-fg);
  }
"""

_THEME_JS = """
  (function () {
    var root = document.documentElement;
    try {
      var saved = localStorage.getItem('f2dc-theme');
      if (saved) { root.setAttribute('data-theme', saved); }
    } catch (e) {}
    window.f2ToggleTheme = function () {
      var next = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
      root.setAttribute('data-theme', next);
      try { localStorage.setItem('f2dc-theme', next); } catch (e) {}
    };
  })();
"""

_SEARCH_JS = """
  (function () {
    window.f2Filter = function (inputId, tableId) {
      var q = (document.getElementById(inputId).value || '').toLowerCase();
      var rows = document.getElementById(tableId).tBodies[0].rows;
      for (var i = 0; i < rows.length; i++) {
        rows[i].style.display = rows[i].innerText.toLowerCase().indexOf(q) >= 0 ? '' : 'none';
      }
    };
  })();
"""


def nav_html(active: str, prefix: str = "") -> str:
    """Render the section nav (relative links honour ``prefix`` for subdirs)."""
    items = [
        ("overview", "Overview", "index.html"),
        ("lineage", "Lineage", "lineage.html"),
        ("erd", "ERD", "erd.html"),
        ("columns", "Columns", "columns.html"),
    ]
    links = "".join(
        f'<a href="{prefix}{href}" class="{"active" if key == active else ""}">{label}</a>'
        for key, label, href in items
    )
    return f'<nav class="f2-nav">{links}</nav>'


def shell(
    *,
    title: str,
    body: str,
    brand_subtitle: str = F2DC_BRAND_SUBTITLE,
    active: str = "overview",
    prefix: str = "",
    extra_js: str = "",
    theme: str = "light",
) -> str:
    """Render the full HTML document for one generated site page."""
    nav = nav_html(active, prefix)
    subtitle = escape(f"{brand_subtitle}")
    return (
        "<!doctype html>\n"
        f'<html lang="en" data-theme="{escape(theme)}">\n'
        "<head>\n"
        '  <meta charset="utf-8" />\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1.0" />\n'
        '  <meta name="referrer" content="same-origin" />\n'
        '  <meta name="robots" content="noindex, nofollow" />\n'
        f"  <title>{escape(title)}</title>\n"
        "  <style>\n"
        f"  {_css_block()}\n"
        f"  {_BASE_CSS}\n"
        "  </style>\n"
        "</head>\n"
        "<body>\n"
        '  <div class="f2-shell">\n'
        '    <header class="f2-header">\n'
        '      <div class="f2-brand">\n'
        '        <span class="f2-brand-mark">f2</span>\n'
        "        <span>\n"
        '          <span class="f2-brand-name">fast2.dev</span>\n'
        f'          <span class="f2-brand-sub">— {subtitle}</span>\n'
        "        </span>\n"
        "      </div>\n"
        '      <div class="f2-row">\n'
        f'        <span class="f2-pill neutral">{escape(title)}</span>\n'
        '        <button class="f2-theme-btn" onclick="f2ToggleTheme()">theme</button>\n'
        "      </div>\n"
        "    </header>\n"
        f"{nav}\n"
        f"{body}\n"
        "  </div>\n"
        f"  <script>{_THEME_JS}{_SEARCH_JS}{extra_js}</script>\n"
        "</body>\n"
        "</html>\n"
    )


def stat(label: str, value: object) -> str:
    return (
        '<div class="f2-stat">'
        f"<dt>{escape(label)}</dt>"
        f"<dd>{escape(str(value))}</dd>"
        "</div>"
    )


def status_pill(state: str) -> str:
    """Render a status pill for a build / resource state."""
    s = (state or "").lower()
    if s in {"success", "ok", "pass"}:
        cls, label = "ok", "success"
    elif s in {"running", "building", "pending"}:
        cls, label = "info", s
    elif s in {"error", "failed", "fail"}:
        cls, label = "err", s or "error"
    elif s in {"warn", "warning"}:
        cls, label = "warn", s
    else:
        cls, label = "neutral", s or "unknown"
    return f'<span class="f2-pill {cls}">{escape(label)}</span>'


def rtype_pill(resource_type: str) -> str:
    """Resource-type pill: source=green tint, seed=blue, model=violet."""
    cls = {
        "source": "ok",
        "seed": "info",
        "snapshot": "info",
    }.get(resource_type, "neutral")
    return f'<span class="f2-pill {cls}">{escape(resource_type or "node")}</span>'


def empty_state(heading: str, message: str) -> str:
    return (
        '<div class="f2-empty">'
        f"<h3>{escape(heading)}</h3>"
        f"<p>{message}</p>"
        "</div>"
    )

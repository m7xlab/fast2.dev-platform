"""Theme tokens + shared HTML helpers used by the f2dc / f2dq iframe shells.

Why a single source of truth? The three layers (dbt-projects, f2dc, f2dq)
need to look like one product. Embedding three upstream shells would
re-introduce three logos, three nav bars, three analytics trackers.
Instead we ship a tiny CSS theme that mirrors the SPA's Mist-light /
Mist-dark tokens (see ``frontend/src/styles/globals.css``) and we render
HTML through one Jinja-free Python formatter so we don't pull Jinja into
the runtime image unnecessarily (it's already there, but the formatter
keeps these pages unit-testable without spinning up the FastAPI app).
"""
from __future__ import annotations

from html import escape
from typing import Any, Mapping

# Brand tokens — pulled from the SPA's ``globals.css`` (Mist-light
# theme). When the SPA flips tokens, this list needs a mirror PR.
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
}


def _css_block(tokens: Mapping[str, str]) -> str:
    """Render the inline CSS rules that depend on the active theme."""
    return f"""
    :root {{
      --f2-bg:           {tokens['bg']};
      --f2-bg-elev:      {tokens['bg-elev']};
      --f2-fg:           {tokens['fg']};
      --f2-fg-muted:     {tokens['fg-muted']};
      --f2-accent:       {tokens['accent']};
      --f2-accent-soft:  {tokens['accent-soft']};
      --f2-ok:           {tokens['ok']};
      --f2-warn:         {tokens['warn']};
      --f2-err:          {tokens['err']};
      --f2-info:         {tokens['info']};
      --f2-border:       {tokens['border']};
      --f2-border-soft:  {tokens['border-soft']};
      --f2-code-bg:      {tokens['code-bg']};
      --f2-shadow:       {tokens['shadow']};
      --f2-radius:       {tokens['radius']};
    }}
    """


_BASE_CSS = """
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; }
  body {
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto,
      'Helvetica Neue', Arial, sans-serif;
    font-size: 14px;
    line-height: 1.5;
    color: var(--f2-fg);
    background: var(--f2-bg);
    -webkit-font-smoothing: antialiased;
    -moz-osx-font-smoothing: grayscale;
  }
  a { color: var(--f2-accent); text-decoration: none; }
  a:hover { text-decoration: underline; }
  code, pre, .f2-mono {
    font-family: 'JetBrains Mono', ui-monospace, 'SF Mono', Menlo, Consolas, monospace;
    font-size: 12.5px;
  }
  .f2-shell { max-width: 1080px; margin: 0 auto; padding: 32px 28px 64px; }
  .f2-header { display: flex; align-items: center; justify-content: space-between;
               gap: 16px; margin-bottom: 24px; }
  .f2-brand { display: inline-flex; align-items: center; gap: 10px; }
  .f2-brand-mark {
    width: 28px; height: 28px; border-radius: 8px;
    background: linear-gradient(135deg, var(--f2-accent), #C2410C);
    color: #fff; display: grid; place-items: center;
    font-weight: 700; font-size: 14px; letter-spacing: -0.5px;
  }
  .f2-brand-name { font-weight: 600; font-size: 14px; letter-spacing: -0.1px; }
  .f2-brand-sub  { color: var(--f2-fg-muted); font-size: 12px; margin-left: 4px; }
  .f2-card {
    background: var(--f2-bg-elev);
    border: 1px solid var(--f2-border);
    border-radius: var(--f2-radius);
    box-shadow: var(--f2-shadow);
    padding: 20px 22px;
    margin-bottom: 16px;
  }
  .f2-card h2 { margin: 0 0 6px; font-size: 15px; font-weight: 600; letter-spacing: -0.1px; }
  .f2-card .f2-sub { color: var(--f2-fg-muted); font-size: 12px; margin-bottom: 12px; }
  .f2-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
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
  .f2-btn {
    display: inline-flex; align-items: center; gap: 6px;
    padding: 6px 12px; border-radius: 8px; font-size: 12.5px; font-weight: 500;
    background: var(--f2-accent); color: #fff; border: none; cursor: pointer;
  }
  .f2-btn:hover { filter: brightness(1.05); text-decoration: none; }
  .f2-btn.ghost { background: var(--f2-border-soft); color: var(--f2-fg); }
  .f2-mono { background: var(--f2-code-bg); padding: 1px 6px; border-radius: 6px; }
  .f2-empty {
    border: 1px dashed var(--f2-border); border-radius: var(--f2-radius);
    padding: 28px; text-align: center; color: var(--f2-fg-muted);
  }
  .f2-empty h3 { color: var(--f2-fg); margin: 0 0 6px; font-size: 14px; }
  .f2-table { width: 100%; border-collapse: collapse; }
  .f2-table th, .f2-table td { padding: 8px 10px; text-align: left;
                               border-bottom: 1px solid var(--f2-border-soft);
                               font-size: 12.5px; }
  .f2-table th { color: var(--f2-fg-muted); font-weight: 500;
                 text-transform: uppercase; letter-spacing: 0.4px; font-size: 11px; }
  details.f2-details summary { color: var(--f2-fg-muted); cursor: pointer; }
  details.f2-details[open] summary { color: var(--f2-fg); margin-bottom: 6px; }
  pre.f2-pre { background: var(--f2-code-bg); padding: 12px; border-radius: 8px;
               overflow: auto; max-height: 320px; }
"""


def shell_skeleton(*, theme: str, title: str, brand_subtitle: str, body: str) -> str:
    """Render the full HTML document for an iframe payload.

    ``theme`` is ``"light"`` or ``"dark"`` (we don't autodetect inside an
    iframe — the SPA that embeds us has already computed the preference;
    pass ``data-theme="..."`` from the parent and we'll honour it).
    """
    tokens = TOKENS_DARK if theme == "dark" else TOKENS_LIGHT
    # Build the doctype line with explicit substitution so the CSS
    # braces inside ``_css_block``/``_BASE_CSS`` don't confuse
    # ``str.format``. CSS uses literal ``{``/``}`` characters which
    # would otherwise raise ``KeyError``.
    doctype = "<!doctype html>"
    html_tag = f'<html lang="en" data-theme="{escape(theme)}">'
    return (
        f"{doctype}\n"
        f"{html_tag}\n"
        "<head>\n"
        '  <meta charset="utf-8" />\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1.0" />\n'
        '  <meta name="referrer" content="same-origin" />\n'
        '  <meta name="robots" content="noindex, nofollow" />\n'
        f"  <title>{escape(title)}</title>\n"
        "  <style>\n"
        f"  {_css_block(tokens)}\n"
        f"  {_BASE_CSS}\n"
        "  </style>\n"
        "</head>\n"
        "<body>\n"
        '  <div class="f2-shell">\n'
        '    <header class="f2-header">\n'
        '      <div class="f2-brand">\n'
        '        <span class="f2-brand-mark">f2</span>\n'
        '        <span>\n'
        '          <span class="f2-brand-name">fast2.dev</span>\n'
        f'          <span class="f2-brand-sub">— {escape(brand_subtitle)}</span>\n'
        "        </span>\n"
        "      </div>\n"
        "      <span class=\"f2-pill neutral\">forked &amp; themed by fast2.dev</span>\n"
        "    </header>\n"
        f"{body}\n"
        "  </div>\n"
        "</body>\n"
        "</html>\n"
    )


def status_pill(state: str) -> str:
    """Render a status pill for a build / regeneration state."""
    s = (state or "").lower()
    if s in {"success", "ok"}:
        cls, label = "ok", "success"
    elif s in {"running", "building", "pending"}:
        cls, label = "info", s
    elif s in {"error", "failed"}:
        cls, label = "err", s or "error"
    elif s in {"warn", "warning"}:
        cls, label = "warn", s
    elif s in {"never"}:
        cls, label = "neutral", "never built"
    else:
        cls, label = "neutral", s or "unknown"
    return f'<span class="f2-pill {cls}">{escape(label)}</span>'


def stat(label: str, value: Any) -> str:
    return (
        '<div class="f2-stat">'
        f"<dt>{escape(label)}</dt>"
        f"<dd>{escape(str(value))}</dd>"
        "</div>"
    )


def _safe_table(rows: list[tuple[str, str, str]]) -> str:
    """Render a (name, status, last_seen) table.

    ``rows[i]`` is ``(name, status, last_seen)``; status is rendered via
    :func:`status_pill`. Returns the empty string if no rows are supplied
    so callers can drop the table without checking.
    """
    if not rows:
        return ""
    body_rows = "\n".join(
        "<tr>"
        f"<td>{escape(name)}</td>"
        f"<td>{status_pill(status)}</td>"
        f"<td>{escape(last_seen)}</td>"
        "</tr>"
        for name, status, last_seen in rows
    )
    return (
        '<table class="f2-table">'
        "<thead><tr><th>model</th><th>status</th><th>last seen</th></tr></thead>"
        f"<tbody>{body_rows}</tbody>"
        "</table>"
    )
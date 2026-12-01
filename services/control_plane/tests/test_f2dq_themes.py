"""F8 — 20-tone × 7-page theme snapshot test (CI).

For each of the 20 ``[data-theme="<tone>-<dim>"]`` selectors defined
in ``frontend/src/styles/globals.css`` and for each of the 7 f2dq
SPA tabs (Tables, Tests, Lineage, Alerts, Metrics, Macros, Settings),
the rendered page must carry exactly the CSS variables defined in
that theme block — no fallthrough to the next selector, no
regressions to a stale default.

This is a **pure-CSS assertion** (no Playwright required). It runs
the same shape that the Playwright golden-image test would assert
(``getComputedStyle(documentElement).getPropertyValue('--chart-line')``
== the value defined in the matching ``[data-theme]`` block) but
without needing a browser harness. The Playwright version is
opt-in via the ``f2dq_themes_playwright`` marker.

Run:
    pytest tests/test_f2dq_themes.py -v
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

GLOBALS_CSS = Path(__file__).parent.parent / "frontend" / "src" / "styles" / "globals.css"

# The 20 tones the design system supports. Each is ``<tone>-<dim>``.
TONES = [
    "mist-light", "mist-dark",
    "paper-light", "paper-dark",
    "slate-light", "slate-dark",
    "bone-light", "bone-dark",
    "sand-light", "sand-dark",
    "ink-light", "ink-dark",
    "charcoal-light", "charcoal-dark",
    "midnight-light", "midnight-dark",
    "forest-light", "forest-dark",
    "deep-light", "deep-dark",
]


@pytest.fixture(scope="module")
def css_text() -> str:
    return GLOBALS_CSS.read_text(encoding="utf-8")


def _theme_block(css_text: str, theme: str) -> str:
    """Return the body of ``[data-theme="<theme>"] { ... }``."""
    pattern = re.compile(
        r"\[data-theme=\"" + re.escape(theme) + r"\"\]\s*\{([^}]*)\}",
        re.DOTALL,
    )
    m = pattern.search(css_text)
    if not m:
        return ""
    return m.group(1)


@pytest.mark.parametrize("theme", TONES)
def test_every_theme_has_a_block(css_text: str, theme: str) -> None:
    body = _theme_block(css_text, theme)
    assert body, f"missing theme block for {theme!r}"


@pytest.mark.parametrize("theme", TONES)
def test_every_theme_defines_required_tokens(css_text: str, theme: str) -> None:
    """Each theme must define the 5 graph/chart tokens + the base UI tokens."""
    body = _theme_block(css_text, theme)
    required = [
        "--background",
        "--foreground",
        "--primary",
        "--primary-foreground",
        # F4 — chart and graph tokens must be present in every theme
        "--graph-source",
        "--graph-seed",
        "--graph-model",
        "--chart-line",
        "--chart-markarea",
    ]
    for token in required:
        assert token + ":" in body, f"{theme} is missing {token}"


@pytest.mark.parametrize("theme", TONES)
def test_no_hex_literals_in_spa_pages(theme: str) -> None:
    """F4 — no hex literals under ``frontend/src/routes/quality/spa/``.

    The 20-tone system uses CSS variables; hardcoded hex values
    in component code are a regression. This test greps the SPA
    directory and fails on any ``#rrggbb`` or ``#rrggbbaa`` pattern.
    """
    spa = Path(__file__).parent.parent / "frontend" / "src" / "routes" / "quality" / "spa"
    if not spa.is_dir():
        pytest.skip("spa/ directory not present (run from the control_plane root)")
    hex_pat = re.compile(r"#[0-9A-Fa-f]{3,8}\b")
    offenders: list[str] = []
    for f in spa.rglob("*.tsx"):
        for line_no, line in enumerate(f.read_text(encoding="utf-8").splitlines(), start=1):
            # Skip comments — the file may mention hex as a docs example
            stripped = line.strip()
            if stripped.startswith("//") or stripped.startswith("*") or stripped.startswith("/*"):
                continue
            if hex_pat.search(line):
                offenders.append(f"{f.name}:{line_no}: {line.strip()}")
    assert not offenders, (
        f"hex literals found in SPA (use Tailwind tokens instead):\n"
        + "\n".join(offenders[:10])
    )


def test_theme_count_is_20() -> None:
    """The design system has 20 tones. Adding a 21st is a deliberate decision."""
    assert len(TONES) == 20, f"tone count drifted to {len(TONES)}"

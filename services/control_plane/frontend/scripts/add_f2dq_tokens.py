"""One-off: add 5 f2dq tokens to every [data-theme] block in globals.css.

Run from the repo root: ``python frontend/scripts/add_f2dq_tokens.py``.
This file lives in the repo (not /tmp) so it is version-controlled and
idempotent.
"""
import re
from pathlib import Path

GLOBALS_CSS = Path(
    "/home/m7xadmin/Desktop/Documents/Development-Projects/Fast2.Dev"
    "/fast2.dev/services/control_plane/frontend/src/styles/globals.css"
)

# (graph_source, graph_seed, graph_model, chart_line, chart_markarea)
TOKENS = {
    "mist":    ("#3A7A4F", "#3A6FB2", "#7A3A8A", "#3A6FB2", "rgba(58, 111, 178, 0.18)"),
    "paper":   ("#2E6F4A", "#2C5FA8", "#6E2E80", "#2C5FA8", "rgba(44, 95, 168, 0.16)"),
    "slate":   ("#4F8A6E", "#4A7AB0", "#8A4F9E", "#4A7AB0", "rgba(74, 122, 176, 0.18)"),
    "bone":    ("#4A6A3A", "#3A5A8A", "#7A4A8E", "#3A5A8A", "rgba(58, 90, 138, 0.18)"),
    "sand":    ("#5A7A3A", "#3A6A8A", "#8A5A3A", "#3A6A8A", "rgba(58, 106, 138, 0.16)"),
    "ink":     ("#5A8A6E", "#5A7AAA", "#8A5AAE", "#5A7AAA", "rgba(90, 122, 170, 0.20)"),
    "charcoal":("#6A9A7E", "#6A8ABA", "#9A6ABE", "#6A8ABA", "rgba(106, 138, 186, 0.20)"),
    "midnight":("#5BA77B", "#5B8FCF", "#9F5BCF", "#5B8FCF", "rgba(91, 143, 207, 0.20)"),
    "forest":  ("#7ABF8A", "#6A9ACF", "#B07ACF", "#6A9ACF", "rgba(106, 154, 207, 0.20)"),
    "deep":    ("#8AAF6A", "#6A8FAF", "#BF8A6A", "#6A8FAF", "rgba(106, 143, 175, 0.18)"),
}

text = GLOBALS_CSS.read_text(encoding="utf-8")

def repl(match: re.Match) -> str:
    block = match.group(0)
    tone = match.group("tone")
    source, seed, model, line, mark = TOKENS[tone]
    if "--graph-source" in block:
        return block
    inject = (
        f"\n  --graph-source: {source};"
        f"\n  --graph-seed: {seed};"
        f"\n  --graph-model: {model};"
        f"\n  --chart-line: {line};"
        f"\n  --chart-markarea: {mark};"
    )
    new_block = re.sub(
        r"(--radius:[^;]+;)",
        r"\1" + inject,
        block,
        count=1,
    )
    return new_block

pattern = re.compile(
    r'\[data-theme="(?P<tone>[a-z]+)-(?P<dim>light|dark)"\]\s*\{[^}]*\}',
    re.DOTALL,
)
new_text, count = pattern.subn(repl, text)
GLOBALS_CSS.write_text(new_text, encoding="utf-8")
print(f"updated {count} theme blocks")

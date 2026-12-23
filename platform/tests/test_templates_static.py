"""Offline checks for every chart template: renders, parses as YAML, embedded shell scripts
pass ``bash -n``, and unquoted heredocs do not contain ``$$`` (the shell expands it to its
PID, which turned a PostgreSQL ``DO $$ ... $$`` block into a syntax error on a live deploy).
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from jinja2 import ChainableUndefined, Environment, FileSystemLoader, TemplateSyntaxError, select_autoescape

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = sorted(p for p in (ROOT / "charts").rglob("template_*") if p.suffix in (".yaml", ".yml", ".j2"))
SHELL_HINT = re.compile(r"^\s*(set -e|#!/bin/(ba)?sh|if \[|for \w+ in |kubectl |vault |curl )", re.M)
UNQUOTED_HEREDOC = re.compile(r"<<-?[ \t]*([A-Za-z_][A-Za-z0-9_]*)\b")


class _Placeholder(ChainableUndefined):
    def __str__(self) -> str:  # renders like a real short value so YAML stays valid
        return "placeholder"

    def __iter__(self):
        return iter(())

    def __call__(self, *args, **kwargs):
        return self

    def __getitem__(self, key):
        return self

    def __eq__(self, other):
        return False

    def __hash__(self):
        return 0

    __lt__ = __le__ = __gt__ = __ge__ = __eq__

    def __bool__(self):
        return False

    def __int__(self):
        return 0

    __add__ = __radd__ = __sub__ = __mul__ = __mod__ = __truediv__ = lambda self, *a: self


def _render(path: Path) -> str:
    env = Environment(autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False), loader=FileSystemLoader(str(path.parent)), undefined=_Placeholder)
    env.policies["json.dumps_kwargs"] = {"sort_keys": True, "default": str}
    try:
        return env.get_template(path.name).render()
    except TemplateSyntaxError as e:
        if "{{ ." in path.read_text() or "{{- ." in path.read_text():
            pytest.skip(f"Helm-style values, not a Jinja template ({e.message})")
        raise


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from _strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v)


def _scripts(rendered: str) -> list[str]:
    docs = [d for d in yaml.safe_load_all(rendered) if d is not None]
    return [s for d in docs for s in _strings(d)
            if "\n" in s and SHELL_HINT.search(s) and "python" not in s.lstrip().splitlines()[0]
            and not s.lstrip().startswith(("import ", "from "))]


def _unquoted_heredoc_bodies(script: str):
    lines = script.splitlines()
    i = 0
    while i < len(lines):
        m = UNQUOTED_HEREDOC.search(lines[i])
        if m:
            end = m.group(1)
            body = []
            i += 1
            while i < len(lines) and lines[i].strip() != end:
                body.append(lines[i])
                i += 1
            yield "\n".join(body)
        i += 1


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: str(p.relative_to(ROOT / "charts")))
def test_template_renders_and_parses(path):
    rendered = _render(path)
    if path.suffix in (".yaml", ".yml"):
        list(yaml.safe_load_all(rendered))


@pytest.mark.parametrize("path", [p for p in TEMPLATES if p.suffix in (".yaml", ".yml")],
                         ids=lambda p: str(p.relative_to(ROOT / "charts")))
def test_embedded_scripts(path):
    for script in _scripts(_render(path)):
        for body in _unquoted_heredoc_bodies(script):
            bad = [ln.strip() for ln in body.splitlines() if re.search(r"(?<!\\)\$\$", ln)]
            assert not bad, f"unescaped $$ in unquoted heredoc (expands to the shell PID): {bad[:2]}"
        if shutil.which("bash"):
            res = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True)
            assert res.returncode == 0, f"bash -n failed:\n{res.stderr}\n--- script ---\n{script[:800]}"

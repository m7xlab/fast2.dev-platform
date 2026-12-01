"""Build descriptions for pull requests opened by the control plane.

Repos usually validate PR descriptions against their own
``pull_request_template.md`` (a filled "Summary" section, at least one
ticked "Type of change" box). A fixed body breaks as soon as someone
edits that template, so the body is built in this order:

1. ``smart`` mode (default): read the repo's template from the clone the
   PR is created from, put the generated summary under its summary
   heading and tick the "type of change" box that matches the PR kind.
2. The stored template for the kind (editable in Admin → PR
   descriptions), or the built-in default when nothing is stored.
3. If rendering fails for any reason, a plain body — a PR is always
   opened.

Every body starts with ``MARKER`` so pipelines can recognise PRs opened
by the control plane.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger("control_plane.dbt_mgmt.pr_body")

MARKER = "<!-- fast2dev:control-plane -->"
MODES = ("smart", "stored")

REPO_TEMPLATE_PATHS = (
    ".github/pull_request_template.md",
    ".github/PULL_REQUEST_TEMPLATE.md",
    "pull_request_template.md",
    "docs/pull_request_template.md",
    ".gitlab/merge_request_templates/Default.md",
    ".gitea/pull_request_template.md",
)


@dataclass(frozen=True)
class Kind:
    key: str
    label: str
    checkbox_keywords: tuple[str, ...]


KINDS: dict[str, Kind] = {
    "config_change": Kind("config_change", "Configuration change", ("configuration", "config")),
    "rename": Kind("rename", "Project rename", ("refactor", "configuration", "config")),
    "new_project": Kind("new_project", "New dbt project", ("new model", "new project", "new source")),
}

PLACEHOLDERS = ("project", "summary", "files", "actor", "branch", "source", "title")

DEFAULT_TEMPLATE = """## 📋 Summary

{summary}

Opened by {actor} from {source} on branch `{branch}`.

**Related Issues:** none

---

## 🧩 Type of Change

- [ ] 🆕 New model(s)
- [ ] ✏️ Model refactoring/optimization
- [ ] 🐛 Bug fix
- [ ] 📊 New source or seed
- [ ] 🧪 Tests (adding or updating tests)
- [ ] 📚 Documentation update
- [ ] ⚙️ Configuration change
- [ ] 🚨 Breaking change

---

## 👥 Reviewer Notes

Changed files:
{files}
"""


@dataclass
class PrContext:
    kind: str
    project: str
    summary: str
    files: list[str] = field(default_factory=list)
    actor: str = "Data Project Management"
    branch: str = ""
    source: str = "Data Project Management (`/dbt/manage`)"
    title: str = ""

    def values(self) -> dict[str, str]:
        files = "\n".join(f"- `{f}`" for f in self.files) or "- (none listed)"
        return {
            "project": self.project,
            "summary": self.summary.strip(),
            "files": files,
            "actor": self.actor,
            "branch": self.branch,
            "source": self.source,
            "title": self.title,
        }


@dataclass
class PrBody:
    body: str
    strategy: str
    warning: str | None = None


def render_placeholders(template: str, ctx: PrContext) -> str:
    """Replace only the known ``{name}`` placeholders; other braces stay."""
    values = ctx.values()
    return re.sub(
        r"\{(" + "|".join(PLACEHOLDERS) + r")\}",
        lambda m: values[m.group(1)],
        template,
    )


_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*)$")
_CHECKBOX = re.compile(r"^(\s*[-*+]\s+)\[( |x|X)\](\s+)(.*)$")
_RULE = re.compile(r"^\s{0,3}(-{3,}|\*{3,}|_{3,})\s*$")


def _section_end(lines: list[str], start: int) -> int:
    for i in range(start + 1, len(lines)):
        if _HEADING.match(lines[i]) or _RULE.match(lines[i]):
            return i
    return len(lines)


def _tick(lines: list[str], kind: Kind) -> bool:
    """Tick the first checkbox in the type-of-change section matching the kind."""
    for i, line in enumerate(lines):
        h = _HEADING.match(line)
        if not h or "type of change" not in h.group(1).lower():
            continue
        end = _section_end(lines, i)
        boxes = [(j, _CHECKBOX.match(lines[j])) for j in range(i + 1, end)]
        boxes = [(j, m) for j, m in boxes if m]
        for keyword in kind.checkbox_keywords:
            for j, m in boxes:
                if keyword in m.group(4).lower():
                    lines[j] = f"{m.group(1)}[x]{m.group(3)}{m.group(4)}"
                    return True
        return False
    return False


def fill_repo_template(repo_template: str, ctx: PrContext) -> str | None:
    """Fill the repo's PR template, or ``None`` if it cannot be matched."""
    kind = KINDS.get(ctx.kind)
    if kind is None or not repo_template.strip():
        return None
    lines = repo_template.splitlines()
    summary_at = next(
        (
            i for i, line in enumerate(lines)
            if (h := _HEADING.match(line)) and "summary" in h.group(1).lower()
        ),
        None,
    )
    if summary_at is None or not _tick(lines, kind):
        return None
    values = ctx.values()
    insert = [
        "",
        values["summary"],
        "",
        f"Opened by {values['actor']} from {values['source']} on branch `{values['branch']}`.",
        "",
        "Changed files:",
        values["files"],
    ]
    lines[summary_at + 1:summary_at + 1] = insert
    return "\n".join(lines).rstrip() + "\n"


def read_repo_template(root: Path | str | None) -> str | None:
    if not root:
        return None
    base = Path(root)
    for rel in REPO_TEMPLATE_PATHS:
        path = base / rel
        try:
            if path.is_file():
                return path.read_text(encoding="utf-8")
        except OSError:
            continue
    return None


def _with_marker(body: str) -> str:
    return body if body.startswith(MARKER) else f"{MARKER}\n{body}"


def compose(ctx: PrContext, *, mode: str, stored_template: str | None, repo_template: str | None) -> PrBody:
    """Pure body builder (no I/O) — used by ``build`` and the admin preview."""
    try:
        if mode == "smart" and repo_template:
            filled = fill_repo_template(repo_template, ctx)
            if filled:
                return PrBody(_with_marker(filled), "repo_template")
        template = stored_template or DEFAULT_TEMPLATE
        body = render_placeholders(template, ctx)
        kind = KINDS.get(ctx.kind)
        if kind and template is DEFAULT_TEMPLATE:
            lines = body.splitlines()
            _tick(lines, kind)
            body = "\n".join(lines) + "\n"
        return PrBody(_with_marker(body), "stored" if stored_template else "default")
    except Exception as exc:  # noqa: BLE001 - a PR must always be opened
        logger.warning("PR body rendering failed for %s: %s", ctx.kind, exc)
        plain = f"{ctx.summary.strip()}\n\nChanged files:\n{ctx.values()['files']}\n"
        return PrBody(_with_marker(plain), "fallback", f"PR description template failed: {exc}")


async def load_setting(kind: str) -> tuple[str, str | None]:
    """``(mode, stored_template)`` for a kind; defaults when unset or the DB is down."""
    try:
        from app.db import SessionLocal
        from app.models.pr_templates import PrTemplate

        async with SessionLocal() as session:
            row = await session.get(PrTemplate, kind)
        if row is not None:
            mode = row.mode if row.mode in MODES else "smart"
            return mode, row.body_template or None
    except Exception as exc:  # noqa: BLE001
        logger.warning("PR template lookup failed for %s: %s", kind, exc)
    return "smart", None


async def build(ctx: PrContext, repo_root: Path | str | None) -> PrBody:
    mode, stored = await load_setting(ctx.kind)
    return compose(ctx, mode=mode, stored_template=stored, repo_template=read_repo_template(repo_root))

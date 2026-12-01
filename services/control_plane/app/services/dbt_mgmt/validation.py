"""Pre-publish validation for dbt config files.

Produces findings in the same row shape the CI runner parses
(``services/cicd/runner/src/fast2dev_ci/checks.py:parse_yamllint``)::

    {"file": "...", "loc": "12:3", "level": "error|warning",
     "rule": "...", "message": "..."}

so the SPA renders exactly what CI will print. Phase 1 runs yamllint
against the project's own ``yamllint-config.yaml`` when present (same
behaviour as ``checks.py:yaml_lint``) and falls back to the CI default
ruleset otherwise.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

DEFAULT_CONFIG = (
    "{extends: default, rules: {document-start: disable, line-length: "
    "disable, truthy: disable}}"
)


def _rows_from_yamllint(text: str, filename: str) -> list[dict[str, str]]:
    """Translate ``yamllint`` output into parse_yamllint-compatible rows."""
    import re

    pattern = re.compile(
        r"^(?P<line>\d+):(?P<col>\d+):\s+\[(?P<level>\w+)\]\s+"
        r"(?P<msg>.*?)\s+\((?P<rule>[\w-]+)\)$"
    )
    rows: list[dict[str, str]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = pattern.match(line)
        if m:
            rows.append(
                {
                    "file": filename,
                    "loc": f"{m.group('line')}:{m.group('col')}",
                    "level": m.group("level").lower(),
                    "rule": m.group("rule"),
                    "message": m.group("msg").strip(),
                }
            )
        elif "error" in line.lower():
            rows.append(
                {
                    "file": filename,
                    "loc": "1:1",
                    "level": "error",
                    "rule": "syntax",
                    "message": line,
                }
            )
    return rows


def lint_yaml(content: str, filename: str, project_dir: Path | None = None) -> list[dict[str, str]]:
    """Run yamllint on ``content`` using the project's config when present."""
    config_path = (project_dir / "yamllint-config.yaml") if project_dir else None
    try:
        from yamllint import linter
        from yamllint.config import YamlLintConfig

        if config_path and config_path.is_file():
            config = YamlLintConfig(config_path.read_text(encoding="utf-8"))
        else:
            # Same default ruleset the CI runner falls back to
            # (``fast2dev_ci.checks:yaml_lint``).
            config = YamlLintConfig(DEFAULT_CONFIG)
    except ImportError:  # pragma: no cover — image always ships yamllint
        return [
            {
                "file": filename,
                "loc": "1:1",
                "level": "warning",
                "rule": "tooling",
                "message": "yamllint not installed; syntax not checked",
            }
        ]

    problems = linter.run(content, config)
    rows: list[dict[str, str]] = []
    for p in problems:
        rows.append(
            {
                "file": filename,
                "loc": f"{p.line}:{p.column}",
                "level": p.level,
                "rule": p.rule,
                "message": p.message,
            }
        )
    return rows


def validate_content(
    *, content: str, filename: str, kind: str, project_dir: Path | None = None
) -> dict[str, Any]:
    """Validate one staged config file. Returns ``{ok, findings}``."""
    findings: list[dict[str, str]]
    if kind == "yaml":
        findings = lint_yaml(content, filename, project_dir)
    else:
        # INI (.sqlfluff) — yamllint does not apply; only reject empties.
        findings = []
        if not content.strip():
            findings.append(
                {
                    "file": filename,
                    "loc": "1:1",
                    "level": "error",
                    "rule": "empty",
                    "message": "file is empty",
                }
            )
    errors = [f for f in findings if f["level"] == "error"]
    return {
        "file": filename,
        "ok": not errors,
        "findings": findings,
        "error_count": len(errors),
        "warning_count": len(findings) - len(errors),
    }

"""E2E settings of a project.

The project's ``dbt_airflow_variables.yml`` decides; platform defaults fill what it leaves unset.
"""
from __future__ import annotations

import os
import re
from typing import Any

from .project import Project
from .util import as_bool

DEFAULTS = {
    "E2E_MODE_EMPTY": True,
    "DBT_MODEL_SHARDING": True,
    "DBT_MODEL": True,
    "EXTRA_E2E_POOL": False,
    "SOURCE_E2E_TABLESAMPLE": False,
}

E2E_ONLY_KEYS = ("E2E_MODE_EMPTY", "SOURCE_E2E_TABLESAMPLE", "DATA_QUALITY_FORCE_E2E", "EXTRA_E2E_POOL")


def production_values(values: dict[str, Any]) -> dict[str, Any]:
    """A production DAG never sees E2E-only keys, whatever the project file says."""
    return {k: v for k, v in values.items() if k not in E2E_ONLY_KEYS}


F2DQ_TESTS = (
    "assert_equal",
    "assert_false",
    "assert_greater",
    "assert_greater_equal",
    "assert_in_range",
    "assert_less",
    "assert_less_equal",
    "assert_true",
    "metric_equal_to",
    "metric_expression_is_true",
    "metric_in_range",
)
_QUALITY_CODE = re.compile(
    r"\bf2dq\.\w"
    r"|\bref\(\s*['\"]f2dq['\"]"
    r"|\bref\(\s*['\"]f2dq_\w+['\"]"
    r"|^\s*-\s*(?:f2dq\.)?(?:" + "|".join(F2DQ_TESTS) + r")\b",
    re.MULTILINE,
)
_CODE_DIRS = ("models", "macros", "tests", "snapshots", "analyses", "seeds")


def flag(values: dict[str, Any], name: str) -> bool:
    raw = values.get(name)
    if raw is None or str(raw).strip() == "":
        return DEFAULTS[name]
    return as_bool(raw)


def resolved(values: dict[str, Any]) -> dict[str, str]:
    """The E2E flags as the DAG templates read them: 'True' or 'False'."""
    return {name: "True" if flag(values, name) else "False" for name in DEFAULTS}


def use_tablesample(values: dict[str, Any]) -> bool:
    """Samples only matter when E2E reads data; an empty run reads zero rows from every source."""
    return not flag(values, "E2E_MODE_EMPTY") and flag(values, "SOURCE_E2E_TABLESAMPLE")


def quality_usage(project: Project) -> str | None:
    """The first file whose models, tests or macros call f2dq code, so it cannot compile without the package.

    ``f2dq_*`` meta keys (``f2dq_monitored``, ``f2dq_time_filter``) do not count: they need no package.
    """
    for folder in _CODE_DIRS:
        base = project.path / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.suffix not in (".sql", ".yml", ".yaml") or not path.is_file():
                continue
            if _QUALITY_CODE.search(path.read_text(errors="ignore")):
                return str(path.relative_to(project.path))
    return None


def project_uses_quality(project: Project) -> bool:
    return quality_usage(project) is not None


def quality_decision(project: Project, values: dict[str, Any]) -> tuple[bool, str]:
    """Whether an E2E run keeps f2dq, and why."""
    if as_bool(values.get("DATA_QUALITY_FORCE_E2E")):
        return True, "DATA_QUALITY_FORCE_E2E is 'True' in dbt_airflow_variables.yml"
    if as_bool(os.environ.get("DATA_QUALITY_FORCE_E2E")):
        return True, "DATA_QUALITY_FORCE_E2E is on in the platform CI settings"
    used_in = quality_usage(project)
    if used_in:
        return True, f"f2dq code is used in {used_in}"
    return False, "no model, test or macro calls f2dq code (f2dq_* meta keys need no package)"


def force_quality(project: Project, values: dict[str, Any]) -> bool:
    """Keep f2dq for an E2E run: the project uses it in code, or asks for it."""
    return quality_decision(project, values)[0]


def describe(values: dict[str, Any]) -> list[str]:
    """The E2E settings of a run in plain words, for the CI log."""
    empty = flag(values, "E2E_MODE_EMPTY")
    lines = [
        "empty run: on (dbt run --empty, zero rows read and written)" if empty
        else "empty run: off (models are built from real data)",
    ]
    if empty:
        lines.append("table samples: not used in an empty run")
    elif flag(values, "SOURCE_E2E_TABLESAMPLE"):
        lines.append("table samples: on (1% of each source)")
    else:
        lines.append("table samples: off (full sources)")
    lines.append("tasks: one per model" if flag(values, "DBT_MODEL_SHARDING") else "tasks: all models in one batch")
    if not flag(values, "DBT_MODEL"):
        lines.append("models: not run")
    lines.append("pool: extra E2E pool" if flag(values, "EXTRA_E2E_POOL") else "pool: default pool")
    return lines

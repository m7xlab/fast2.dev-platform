"""Detect f2dq generate failures caused by warehouse objects not built yet.

The f2dq tables/datasets are created by the ``f2dq_quality_checks`` task in
the customer's Airflow DAG. Until that task has run once, every export macro
fails with a warehouse "not found" error. Those failures are not real errors:
the project is ``waiting_for_data`` and the scheduled refresh keeps retrying
until the tables appear.
"""
from __future__ import annotations

import re
from typing import Optional

WAITING_STATUS = "waiting_for_data"

WAITING_MESSAGE = "No data yet — results appear after the first pipeline run."

MISSING_OBJECT_PATTERNS: tuple[re.Pattern[str], ...] = (
    # BigQuery
    re.compile(r"Not found: (?:Dataset|Table) (?P<obj>[\w.:\-`]+)", re.IGNORECASE),
    # Snowflake
    re.compile(
        r"(?:Object|Schema|Table|Database) '?(?P<obj>[\w.\"$]+)'? does not exist or not authorized",
        re.IGNORECASE,
    ),
    re.compile(r"does not exist or not authorized", re.IGNORECASE),
    # DuckDB / MotherDuck
    re.compile(
        r"(?:Table|View|Schema|Catalog) with name (?P<obj>[\w.\"]+) does not exist",
        re.IGNORECASE,
    ),
    # Postgres / Redshift
    re.compile(r'relation "(?P<obj>[^"]+)" does not exist', re.IGNORECASE),
    re.compile(r'schema "(?P<obj>[^"]+)" does not exist', re.IGNORECASE),
    # Fabric / SQL Server
    re.compile(r"Invalid object name '(?P<obj>[^']+)'", re.IGNORECASE),
)


def detect_missing_object(text: Optional[str]) -> Optional[str]:
    """Return the missing object name ("" when unnamed) or None if no match."""
    if not text:
        return None
    for pattern in MISSING_OBJECT_PATTERNS:
        m = pattern.search(text)
        if m:
            obj = m.groupdict().get("obj") or ""
            return obj.strip("`'\".")
    return None


def waiting_message(missing_object: Optional[str]) -> str:
    if missing_object:
        return f"{WAITING_MESSAGE} Missing: {missing_object}."
    return WAITING_MESSAGE

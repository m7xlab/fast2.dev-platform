"""Data Quality enrollment gate (``DATA_QUALITY`` in airflow variables).

A dbt project is eligible for the ``/f2dq`` picker only when its project
directory contains an airflow-variables file with a truthy
``DATA_QUALITY`` flag. Listing stays cheap — this module only reads a
small YAML file; it never runs dbt or generates artefacts.

Recognised filenames (first match wins), matching
``app.routers.dbt_manage._read_airflow_vars``:

* ``dbt_airflow_variables.yml``
* ``k8s_dbt_airflow_variables.yml``
* ``gke_dbt_airflow_variables.yml``
* ``bash_dbt_airflow_variables.yml``
* ``api_dbt_airflow_variables.yml``
* ``variables.yml``

File shape is either a flat mapping or the platform convention
``{BASH_SECRETS_DBT_PRJ_FOO: {DATA_QUALITY: 'True', ...}}``.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("control_plane.quality.eligibility")

AIRFLOW_VARS_FILENAMES: tuple[str, ...] = (
    "dbt_airflow_variables.yml",
    "k8s_dbt_airflow_variables.yml",
    "gke_dbt_airflow_variables.yml",
    "bash_dbt_airflow_variables.yml",
    "api_dbt_airflow_variables.yml",
    "variables.yml",
)

# Truthy / falsey tokens accepted for string values (case-insensitive).
# Booleans and ints from YAML are handled separately in :func:`is_truthy`.
_TRUTHY_STRINGS = frozenset({"true", "1", "yes", "on", "y"})
_FALSEY_STRINGS = frozenset({"false", "0", "no", "off", "n", ""})


def is_truthy(value: Any) -> bool:
    """Return True for ``True`` / ``true`` / ``1`` / ``yes`` (etc.).

    Anything unrecognised is false — enrollment is opt-in.
    """
    if value is True:
        return True
    if value is False or value is None:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value == 1
    if isinstance(value, str):
        token = value.strip().lower()
        if token in _TRUTHY_STRINGS:
            return True
        if token in _FALSEY_STRINGS:
            return False
        return False
    return False


def _unwrap_airflow_doc(doc: Any) -> dict[str, Any]:
    """Normalise flat vs nested ``{SECRET_KEY: {VARS…}}`` shapes."""
    if not isinstance(doc, dict) or not doc:
        return {}
    # Nested platform shape: single outer key whose value is the vars map.
    if len(doc) == 1:
        inner = next(iter(doc.values()))
        if isinstance(inner, dict) and (
            "DATA_QUALITY" in inner
            or "DBT_PROJECT_NAME" in inner
            or "DAG_ID" in inner
        ):
            return inner
    return doc


def read_airflow_variables(project_dir: Path) -> dict[str, Any]:
    """Load the first airflow-variables file found under ``project_dir``."""
    try:
        import yaml
    except ImportError:  # pragma: no cover — pyyaml is a hard dep
        logger.error("PyYAML not available; cannot read DATA_QUALITY flag")
        return {}

    for name in AIRFLOW_VARS_FILENAMES:
        path = project_dir / name
        if not path.is_file():
            continue
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, UnicodeError) as exc:
            logger.warning("could not read %s: %s", path, exc)
            continue
        except Exception as exc:  # noqa: BLE001 — yaml parse errors
            logger.warning("could not parse %s: %s", path, exc)
            continue
        return _unwrap_airflow_doc(raw)
    return {}


def data_quality_flag(project_dir: Path) -> Optional[Any]:
    """Return the raw ``DATA_QUALITY`` value, or ``None`` if absent."""
    vars_ = read_airflow_variables(project_dir)
    if "DATA_QUALITY" not in vars_:
        return None
    return vars_.get("DATA_QUALITY")


def is_data_quality_enrolled(project_dir: Path | str) -> bool:
    """True iff ``project_dir`` opts into Data Quality via ``DATA_QUALITY``."""
    path = Path(project_dir)
    if not path.is_dir():
        return False
    if not (path / "dbt_project.yml").is_file():
        return False
    return is_truthy(data_quality_flag(path))

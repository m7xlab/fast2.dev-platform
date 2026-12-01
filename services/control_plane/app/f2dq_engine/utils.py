from typing import Any, Dict, Optional, List, Tuple
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import yaml

_log = logging.getLogger("control_plane.f2dq_engine.utils")
try:
    from yaml import (
        CSafeLoader as SafeLoader
    )
except ImportError:
    from yaml import ( 
        SafeLoader
    )

# fast2.dev fork — we don't ship a PyPI distribution, so there is no
# installed package to introspect for a version. The version field is
# populated from the dbt-side dbt_project.yml (F1) at runtime.
F2DQ_VERSION = "1.0.1"


def get_project_root(kwargs):
    return os.getcwd() if not kwargs.get('project_dir') else os.path.abspath(kwargs['project_dir'])

def load_metadata_from_project(start_date, end_date, interval, kwargs) -> Dict:
    project_root = os.getcwd() if not kwargs.get('project_dir') else os.path.abspath(kwargs['project_dir'])
    project_dict = yaml.safe_load(Path(os.path.join(project_root, 'dbt_project.yml')).read_text())
    packages_dict = yaml.safe_load(Path(os.path.join(project_root, 'packages.yml')).read_text())
    version = F2DQ_VERSION
    metadata = {
        'project_dict': project_dict,
        'packages': packages_dict,
        'version': version,
        'generated_at': datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S'),
        'f2dq_args': {
            'start_date': start_date,
            'end_date': end_date,
            'interval': interval
        }
    }
    return metadata

def normalize_f2dq_json_export(path: str):
    """
    Lowercases every top-level key in the JSON. The SPA depends on
    lowercase keys.
    """
    with open(path, 'r') as f:
        json_data = json.load(f)
    
    normalized_json_data = [{k.lower(): v for k, v in data.items()} for data in json_data]

    # overwrite the original file with the normalized data
    with open(path, 'w+', encoding='utf-8') as f:
        json.dump(normalized_json_data, f)

def parse_dbt_vars(dbt_vars_string) -> Dict[str, Any]:
    dbt_vars = {}
    if dbt_vars_string:
        dbt_vars = safe_load(dbt_vars_string)
        content_type = type(dbt_vars)
        if content_type is not dict:
            raise ValueError('The --dbt-vars argument expected a yaml dictionary, but got {}'.format(content_type.__name__))
    return dbt_vars

def safe_load(content) -> Optional[Dict[str, Any]]:
    return yaml.load(content, Loader=SafeLoader)


# ---------------------------------------------------------------------------
# Namespace dispatch — pick the right dbt macro package at runtime
# ---------------------------------------------------------------------------
#
# The f2dq engine calls dbt run-operations like ``f2dq.generate_overview``.
# The ``f2dq`` dbt package must be installed under
# ``<project>/dbt_packages/``.

_F2DQ_KNOWN_NAMESPACES = ("f2dq",)


def resolve_artefact_dir(
    dbt_target_path: Path | str,
    *,
    for_write: bool = False,
) -> Path:
    """Return the JSON artefact directory under a dbt ``target/``.

    Always ``target/f2dq/``; created when ``for_write`` is set.
    """
    dbt_target_path = Path(dbt_target_path)
    f2dq_dir = dbt_target_path / "f2dq"
    if for_write:
        f2dq_dir.mkdir(parents=True, exist_ok=True)
        return f2dq_dir
    return f2dq_dir


def detect_namespace(project_dir: Path) -> str:
    """Return the dbt macro namespace this project should use.

    Walks ``<project_dir>/dbt_packages/`` looking for the first
    installed package whose ``dbt_project.yml`` declares a ``name:``
    matching one of the known f2dq-compatible namespaces.

    Raises
    ------
    FileNotFoundError
        ``dbt_packages/`` does not exist. The caller is expected to
        have run ``dbt deps`` first; we don't silently auto-install.
    RuntimeError
        No compatible package is installed. We refuse to guess — a
        silent fallback to the wrong namespace would produce
        ``Macro X not found`` errors at run time that are much harder
        to debug than a clear "no f2dq-compatible package" message at
        dispatch time.
    """
    project_dir = Path(project_dir)
    dbt_packages = project_dir / "dbt_packages"
    if not dbt_packages.is_dir():
        raise FileNotFoundError(
            f"dbt_packages/ not found at {dbt_packages}; "
            f"run `dbt deps` before invoking the f2dq engine"
        )

    found: list[str] = []
    for child in sorted(dbt_packages.iterdir()):
        if not child.is_dir():
            continue
        proj_yml = child / "dbt_project.yml"
        if not proj_yml.is_file():
            continue
        try:
            cfg = yaml.safe_load(proj_yml.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            _log.warning(
                "could not read %s while detecting namespace: %s", proj_yml, exc
            )
            continue
        name = cfg.get("name")
        if isinstance(name, str) and name in _F2DQ_KNOWN_NAMESPACES:
            found.append(name)

    if not found:
        raise RuntimeError(
            f"no f2dq-compatible dbt package installed under {dbt_packages}; "
            f"add one of {_F2DQ_KNOWN_NAMESPACES} to packages.yml and run dbt deps"
        )

    for ns in _F2DQ_KNOWN_NAMESPACES:
        if ns in found:
            return ns
    return found[0]  # unreachable, but keeps mypy happy

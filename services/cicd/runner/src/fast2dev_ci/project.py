"""A dbt project folder in the data repo and its ``dbt_airflow_variables.yml``."""
from __future__ import annotations

import copy
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .util import CIError, as_bool, info, run

MACROS_DIR = Path(os.environ.get("F2D_DBT_MACROS", "/usr/app/dbt/macros"))
PACKAGE_MACROS = Path(__file__).resolve().parent / "macros"
# Package / name values identifying the f2dq quality package.
QUALITY_PACKAGES = {"f2dq"}
# Substrings matched against git/tarball/local package entries.
QUALITY_GIT_MARKERS = ("dbt-f2dq",)
DBT_QUALITY_EXCLUDE = ("package:f2dq",)


def is_quality_package(entry: dict) -> bool:
    """True for f2dq hub, git, tarball, or local package entries."""
    if not isinstance(entry, dict):
        return False
    if entry.get("package") in QUALITY_PACKAGES or entry.get("name") in QUALITY_PACKAGES:
        return True
    loc = f"{entry.get('git') or ''} {entry.get('tarball') or ''} {entry.get('local') or ''}".lower()
    return any(marker in loc for marker in QUALITY_GIT_MARKERS)


def vars_file_name() -> str:
    return os.environ.get("AIRFLOW_SECRET_FILE_NAME") or "dbt_airflow_variables.yml"


@dataclass
class Project:
    path: Path

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def vars_path(self) -> Path:
        return self.path / vars_file_name()

    def load_vars(self) -> tuple[str, dict[str, Any]]:
        if not self.vars_path.exists():
            raise CIError(f"{self.name}: {self.vars_path.name} not found")
        data = yaml.safe_load(self.vars_path.read_text()) or {}
        if not isinstance(data, dict) or len(data) != 1:
            raise CIError(f"{self.name}: {self.vars_path.name} must have exactly one root key")
        root, values = next(iter(data.items()))
        return root, dict(values or {})

    def dynamic_config(self) -> dict[str, Any] | None:
        path = self.path / "dynamic_dag_config.yml"
        if not path.exists():
            return None
        return yaml.safe_load(path.read_text()) or {}

    def is_dynamic(self) -> bool:
        _, values = self.load_vars()
        return as_bool(values.get("DYNAMIC_DAG"))

    def manifest(self) -> dict[str, Any]:
        import json

        path = self.path / "target" / "manifest.json"
        if not path.exists():
            raise CIError(f"{self.name}: target/manifest.json was not produced")
        return json.loads(path.read_text())

    # ---- dbt helpers -------------------------------------------------------

    def dbt(self, *args: str, check: bool = True, capture: bool = False, quiet: bool = False, label: str | None = None):
        return run(
            ["dbt", *args],
            cwd=self.path,
            check=check,
            capture=capture,
            quiet=quiet,
            label=label,
            env={"DBT_PROFILES_DIR": str(self.path)},
        )

    def drop_quality_packages(self) -> None:
        """f2dq is run by the console, never inside CI/e2e Airflow deps."""
        pkg_file = self.path / "packages.yml"
        if pkg_file.exists():
            data = yaml.safe_load(pkg_file.read_text()) or {}
            packages = data.get("packages") or []
            kept = [p for p in packages if not is_quality_package(p)]
            if len(kept) != len(packages):
                data["packages"] = kept
                pkg_file.write_text(yaml.safe_dump(data, sort_keys=False))
                info(f"{self.name}: removed quality packages (f2dq) from packages.yml for this CI run")
        # Line edits only — do not yaml-dump dbt_project.yml (safe_dump rewrites
        # `macro-paths: [macros]` as a block list and breaks labeling scripts).
        self._disable_quality_project_config()

    def _disable_quality_project_config(self) -> None:
        """Turn off f2dq vars and drop unused models.f2dq config blocks."""
        path = self.path / "dbt_project.yml"
        if not path.exists():
            return
        text = path.read_text()
        original = text
        for key in (
            "f2dq:save_test_history",
            "f2dq:store_table_samples",
        ):
            text = re.sub(
                rf"^([ \t]*{re.escape(key)}:\s*)['\"]?true['\"]?\s*$",
                r"\1false",
                text,
                flags=re.IGNORECASE | re.MULTILINE,
            )
        # Remove top-level models.f2dq blocks (2-space indent).
        text = re.sub(r"(?m)^  f2dq:\n(?:    .*\n)*", "", text)
        if text != original:
            path.write_text(text)
            info(f"{self.name}: disabled quality hooks/config in dbt_project.yml for this CI run")

    def drop_file(self, rel: str) -> None:
        target = self.path / rel
        if target.exists():
            target.unlink()

    def add_macro(self, filename: str) -> None:
        source = PACKAGE_MACROS / filename
        if not source.exists():
            source = MACROS_DIR / filename
        if not source.exists():
            raise CIError(f"macro {filename} not found in {PACKAGE_MACROS} or {MACROS_DIR}")
        dest = self.path / "macros" / "f2d_ci" / filename
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)

    def deps(self) -> None:
        self.dbt("deps", "--quiet", quiet=True, label="dbt deps")


def load(repo: Path, name: str) -> Project:
    path = repo / name
    if not (path / "dbt_project.yml").exists():
        raise CIError(f"{name} is not a dbt project (no dbt_project.yml)")
    return Project(path)


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out

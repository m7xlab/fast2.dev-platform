"""A dbt project folder and its Airflow variables / profiles."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .util import BIError, as_bool, info, is_falsey, run

QUALITY_PACKAGES = {"f2dq"}
QUALITY_GIT_MARKERS = ("dbt-f2dq",)
TEST_TARGETS = {"test", "e2e", "e2e_test"}
DBT_EXCLUDE = ("test_type:generic", "test_type:singular", "package:f2dq")


def is_quality_package(entry: dict) -> bool:
    if not isinstance(entry, dict):
        return False
    if entry.get("package") in QUALITY_PACKAGES or entry.get("name") in QUALITY_PACKAGES:
        return True
    loc = f"{entry.get('git') or ''} {entry.get('tarball') or ''} {entry.get('local') or ''}".lower()
    return any(marker in loc for marker in QUALITY_GIT_MARKERS)


def vars_file_name() -> str:
    return os.environ.get("AIRFLOW_SECRET_FILE_NAME") or "dbt_airflow_variables.yml"


def _first_mapping(data: Any) -> dict[str, Any]:
    if isinstance(data, dict):
        if len(data) == 1:
            value = next(iter(data.values()))
            if isinstance(value, dict):
                return dict(value)
        return dict(data)
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                return dict(item)
    raise BIError("variables file must be a mapping or a list of mappings")


@dataclass
class Project:
    path: Path

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def vars_path(self) -> Path:
        return self.path / vars_file_name()

    @property
    def profiles_path(self) -> Path:
        return self.path / "profiles.yml"

    @property
    def dbt_project_path(self) -> Path:
        return self.path / "dbt_project.yml"

    def load_vars(self) -> dict[str, Any]:
        if not self.vars_path.exists():
            raise BIError(f"{self.vars_path.name} not found in {self.path}")
        data = yaml.safe_load(self.vars_path.read_text()) or {}
        return _first_mapping(data)

    def analysis_project(self) -> str:
        """Raw DATA_ANALYSIS_PROJECT: false / true / Lightdash UUID."""
        value = self.load_vars().get("DATA_ANALYSIS_PROJECT", "")
        return "" if value is None else str(value).strip()

    def analysis_enabled(self) -> bool:
        return not is_falsey(self.analysis_project())

    def create_bi_project(self) -> bool:
        """True means 'create/preview a project'; a UUID means 'sync that project'."""
        return as_bool(self.analysis_project())

    def dbt_project_name(self) -> str:
        from_vars = str(self.load_vars().get("DBT_PROJECT_NAME") or "").strip()
        if from_vars:
            return from_vars
        if self.dbt_project_path.exists():
            cfg = yaml.safe_load(self.dbt_project_path.read_text()) or {}
            if cfg.get("name"):
                return str(cfg["name"])
        return self.name

    def export_project_env(self) -> None:
        os.environ["DATA_ANALYSIS_PROJECT"] = self.analysis_project()
        os.environ["DBT_PROJECT_NAME"] = self.dbt_project_name()
        os.environ.setdefault("GIT_BRANCH", "main")

    def profiles(self) -> dict[str, Any]:
        if not self.profiles_path.exists():
            raise BIError(f"profiles.yml not found in {self.path}")
        data = yaml.safe_load(self.profiles_path.read_text()) or {}
        if not isinstance(data, dict) or not data:
            raise BIError("profiles.yml is empty")
        return data

    def profile_name(self) -> str:
        return next(iter(self.profiles().keys()))

    def target(self) -> str:
        if os.environ.get("TARGET"):
            return os.environ["TARGET"]
        profile = self.profiles()[self.profile_name()]
        target = str(profile.get("target") or "").strip()
        if not target:
            raise BIError("no target in profiles.yml and TARGET is unset")
        os.environ["TARGET"] = target
        return target

    def is_test_target(self) -> bool:
        return self.target() in TEST_TARGETS

    def target_config(self) -> dict[str, Any]:
        profile = self.profiles()[self.profile_name()]
        outputs = profile.get("outputs") or {}
        cfg = outputs.get(self.target())
        if not isinstance(cfg, dict):
            raise BIError(f"target {self.target()!r} not found in profiles.yml")
        return cfg

    def export_snowflake_from_profile(self) -> None:
        cfg = self.target_config()
        if cfg.get("warehouse"):
            os.environ.setdefault("SNOWFLAKE_WAREHOUSE", str(cfg["warehouse"]))
        if cfg.get("role"):
            os.environ.setdefault("SNOWFLAKE_ROLE", str(cfg["role"]))

    def export_motherduck_from_profile(self) -> None:
        path = str(self.target_config().get("path") or "")
        if path.startswith("md:"):
            database = path[len("md:"):].split("?", 1)[0]
            if database:
                os.environ.setdefault("MOTHERDUCK_DATABASE", database)

    def target_path(self) -> Path:
        cfg = yaml.safe_load(self.dbt_project_path.read_text()) or {}
        return self.path / (cfg.get("target-path") or "target")

    def manifest(self) -> dict[str, Any]:
        path = self.target_path() / "manifest.json"
        if not path.exists():
            raise BIError(f"{self.name}: {path.name} was not produced")
        return json.loads(path.read_text())

    def drop_quality_packages(self) -> None:
        """f2dq is owned by the console, never by BI metadata sync."""
        pkg_file = self.path / "packages.yml"
        if not pkg_file.exists():
            return
        data = yaml.safe_load(pkg_file.read_text()) or {}
        packages = data.get("packages") or []
        kept = [p for p in packages if not is_quality_package(p)]
        if len(kept) == len(packages):
            return
        data["packages"] = kept
        pkg_file.write_text(yaml.safe_dump(data, sort_keys=False))
        info(f"{self.name}: removed quality packages (f2dq) from packages.yml for this BI run")
        if self.dbt_project_path.exists():
            project_cfg = yaml.safe_load(self.dbt_project_path.read_text()) or {}
            models = project_cfg.get("models") or {}
            if models.pop("f2dq", None) is not None:
                self.dbt_project_path.write_text(yaml.safe_dump(project_cfg, sort_keys=False))

    def dbt(self, *args: str, check: bool = True, capture: bool = False):
        return run(
            ["dbt", *args],
            cwd=self.path,
            check=check,
            capture=capture,
            env={"DBT_PROFILES_DIR": str(self.path)},
        )

    def deps(self) -> None:
        self.dbt("deps", "--quiet")

    def compile(self) -> None:
        self.dbt("compile", "--profiles-dir", ".", "--exclude", *DBT_EXCLUDE, "--quiet")

    def missing_model_relations(self) -> list[str] | None:
        """Own models with no relation in the warehouse, or ``None`` if unknown.

        ``catalog.json`` only lists relations that exist, so a model of this
        project that is missing from it has never been built.
        """
        catalog_path = self.target_path() / "catalog.json"
        if not catalog_path.exists():
            return None
        try:
            existing = set((json.loads(catalog_path.read_text()).get("nodes") or {}).keys())
        except ValueError:
            return None
        cfg = yaml.safe_load(self.dbt_project_path.read_text()) or {}
        package = str(cfg.get("name") or "")
        missing = []
        for uid, node in (self.manifest().get("nodes") or {}).items():
            if node.get("resource_type") != "model" or node.get("package_name") != package:
                continue
            if (node.get("config") or {}).get("materialized") == "ephemeral":
                continue
            if (node.get("config") or {}).get("enabled") is False:
                continue
            if uid not in existing:
                missing.append(str(node.get("name")))
        return sorted(missing)

    def run_empty(self) -> None:
        """Create empty relations only for models never built, so the BI tool can register them.

        Never rebuilds an existing relation: ``dbt run --empty`` over a model
        that already exists replaces its data with zero rows.
        """
        if self.is_test_target():
            info(f"{self.name}: skipping dbt run --empty on test target {self.target()}")
            return
        self.docs_generate()
        missing = self.missing_model_relations()
        if missing is None:
            from .util import warn

            warn(f"{self.name}: no catalog.json, cannot tell which relations exist; not creating empty relations")
            return
        if not missing:
            info(f"{self.name}: every model relation exists; nothing to create")
            return
        info(f"{self.name}: creating empty relations for {len(missing)} model(s) never built: {', '.join(missing)}")
        proc = self.dbt(
            "run",
            "--profiles-dir", ".",
            "--select", *missing,
            "--exclude", *DBT_EXCLUDE,
            "--target", self.target(),
            "--empty",
            "--quiet",
            check=False,
        )
        if proc.returncode != 0:
            from .util import warn

            warn(
                f"{self.name}: some empty relations could not be created (their upstream models are not "
                f"rebuilt yet); they are registered on the next BI sync after the orchestration run"
            )

    def docs_generate(self) -> None:
        # BigQuery often exits 1 on partial catalog failures (e.g. a missing
        # source dataset) while still writing catalog.json. Superset/Metabase
        # only need the manifest; treat a written catalog as success.
        from .util import warn

        proc = self.dbt(
            "docs",
            "generate",
            "--profiles-dir", ".",
            "--exclude", *DBT_EXCLUDE,
            "--target", self.target(),
            "--quiet",
            check=False,
        )
        catalog = self.target_path() / "catalog.json"
        if proc.returncode == 0:
            return
        if catalog.exists() and catalog.stat().st_size > 0:
            warn(
                f"{self.name}: dbt docs generate exited {proc.returncode} but "
                f"catalog.json is present; continuing"
            )
            return
        raise BIError(
            f"command failed ({proc.returncode}): dbt docs "
            f"(catalog.json missing after docs generate)"
        )


def load(project_dir: Path) -> Project:
    path = Path(project_dir)
    if not path.is_dir():
        raise BIError(f"--project-dir {path} does not exist")
    if not (path / "dbt_project.yml").exists():
        raise BIError(f"{path} is not a dbt project (no dbt_project.yml)")
    return Project(path)

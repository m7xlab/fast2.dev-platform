"""Make "Refresh schema" add only what is new to an existing dbt project.

The Airbyte generator writes a complete staging layer (``models/staging/<source>/``
plus ``models/source.yml``) every time. Copied as-is over an existing project it
creates a second staging model per stream and a second definition of the same
source, which breaks ``dbt parse`` and duplicates curated work.

``prune_generated`` runs inside the clone, before the generated files are merged:

* streams the project already covers (a source table is defined, or a model
  calls ``source('<source>', '<table>')``) are dropped from the generated output;
* new tables of a source the project already defines are appended to the YAML
  file that defines it (comments and style kept);
* tables of a source the project does not define yet go to
  ``models/sources/_<source>__sources.yml``;
* generated files never overwrite an existing file.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.services.dbt_mgmt import yaml_edit

logger = logging.getLogger("control_plane.dbt_init.reinit_filter")

_SOURCE_CALL = re.compile(r"""source\(\s*['"]([^'"]+)['"]\s*,\s*['"]([^'"]+)['"]\s*\)""")


@dataclass
class PruneSummary:
    skipped: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    appended: dict[str, list[str]] = field(default_factory=dict)

    @property
    def has_changes(self) -> bool:
        return bool(self.added or self.appended)


def _yml_files(models_dir: Path) -> list[Path]:
    return sorted(p for p in models_dir.rglob("*") if p.suffix in (".yml", ".yaml") and p.is_file())


def existing_sources(models_dir: Path) -> tuple[dict[str, Path], set[tuple[str, str]]]:
    """Source name → defining file, and every defined ``(source, table)``."""
    defining: dict[str, Path] = {}
    tables: set[tuple[str, str]] = set()
    for path in _yml_files(models_dir):
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            continue
        for src in (doc.get("sources") or []) if isinstance(doc, dict) else []:
            name = str((src or {}).get("name") or "")
            if not name:
                continue
            defining.setdefault(name, path)
            for tb in src.get("tables") or []:
                tables.add((name, str((tb or {}).get("name") or "")))
    return defining, tables


def referenced_tables(models_dir: Path) -> set[tuple[str, str]]:
    refs: set[tuple[str, str]] = set()
    for path in models_dir.rglob("*.sql"):
        try:
            refs.update(_SOURCE_CALL.findall(path.read_text(encoding="utf-8")))
        except OSError:
            continue
    return refs


def _append_tables(path: Path, source_name: str, new_tables: list[dict]) -> None:
    raw = path.read_text(encoding="utf-8")
    doc = yaml_edit.parse(raw)
    for src in doc.get("sources") or []:
        if str(src.get("name")) == source_name:
            src.setdefault("tables", [])
            src["tables"].extend(new_tables)
            break
    path.write_text(yaml_edit.dump(doc, style_raw=raw), encoding="utf-8")


def _drop(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def prune_generated(generated_dir: Path, project_dir: Path) -> PruneSummary:
    """Trim ``generated_dir`` to what ``project_dir`` lacks; edit ``project_dir`` sources in place."""
    summary = PruneSummary()
    gen_models = generated_dir / "models"
    gen_source = gen_models / "source.yml"
    dest_models = project_dir / "models"
    if not gen_source.is_file():
        return summary
    if not dest_models.is_dir():
        for src in (yaml.safe_load(gen_source.read_text(encoding="utf-8")) or {}).get("sources") or []:
            summary.added.extend(f"{src['name']}.{t['name']}" for t in src.get("tables") or [])
        return summary

    defining, defined = existing_sources(dest_models)
    covered = defined | referenced_tables(dest_models)
    generated = yaml.safe_load(gen_source.read_text(encoding="utf-8")) or {}

    for src in generated.get("sources") or []:
        name = str(src["name"])
        fresh = []
        for tb in src.get("tables") or []:
            key = f"{name}.{tb['name']}"
            if (name, str(tb["name"])) in covered:
                summary.skipped.append(key)
                _drop(gen_models / "staging" / name / f"stg_{tb['name']}.sql")
                _drop(gen_models / "staging" / name / f"stg_{tb['name']}.yml")
            else:
                fresh.append(tb)
        if not fresh:
            continue
        if name in defining:
            _append_tables(defining[name], name, fresh)
            summary.appended[str(defining[name].relative_to(project_dir))] = [t["name"] for t in fresh]
        else:
            target = gen_models / "sources" / f"_{name}__sources.yml"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                yaml.dump({"version": 2, "sources": [{**src, "tables": fresh}]}, sort_keys=False),
                encoding="utf-8",
            )
            summary.added.extend(f"{name}.{t['name']}" for t in fresh)

    _drop(gen_source)
    for path in sorted(gen_models.rglob("*"), reverse=True):
        rel = path.relative_to(generated_dir)
        if path.is_file() and (project_dir / rel).exists():
            _drop(path)
        elif path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    logger.info(
        "refresh schema: %d stream(s) already in the project, %d new, appended to %d file(s)",
        len(summary.skipped), len(summary.added), len(summary.appended),
    )
    return summary

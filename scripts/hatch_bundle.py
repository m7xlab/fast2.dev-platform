"""Bundle the installer tree and terraform-modules into the f2dev wheel.

Only source files go in: everything the git ignore rules mark as generated
(state, secrets, rendered values, kubeconfigs, Terragrunt caches) stays out,
so the workspace sync in f2dev.launcher can never overwrite a customer file.
"""
from __future__ import annotations

from pathlib import Path

import pathspec
from hatchling.builders.hooks.plugin.interface import BuildHookInterface

BUNDLE = "f2dev/_bundle"
try:
    pathspec.PathSpec.from_lines("gitignore", [])
    _STYLE = "gitignore"
except (KeyError, LookupError):
    _STYLE = "gitwildmatch"

EXTRA_EXCLUDES = [
    ".venv/",
    "venv/",
    "__pycache__/",
    "*.pyc",
    ".DS_Store",
    ".terraform/",
    ".terragrunt-cache/",
    "/tests/",
    "/f2dev/",
    "/cli/state/",
    "_local_docs/",
    "/Dockerfile",
    "/Dockerfile.dockerignore",
    "/build.sh",
    "/requirements-dev.txt",
]


def _spec(root: Path, ignore_file: Path | None) -> pathspec.PathSpec:
    lines = list(EXTRA_EXCLUDES)
    if ignore_file and ignore_file.is_file():
        lines += ignore_file.read_text().splitlines()
    return pathspec.PathSpec.from_lines(_STYLE, lines)


def bundle_files(repo: Path) -> dict[str, str]:
    """Map absolute source path -> path inside the wheel."""
    root_rules = (repo / ".gitignore").read_text().splitlines() if (repo / ".gitignore").is_file() else []
    out: dict[str, str] = {}
    for top in ("platform", "terraform-modules"):
        base = repo / top
        if not base.is_dir():
            raise FileNotFoundError(f"{base} is missing; build from the repository root")
        local = base / ".gitignore"
        spec = _spec(base, local)
        root_spec = pathspec.PathSpec.from_lines(_STYLE, root_rules)
        for p in sorted(base.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(base).as_posix()
            if spec.match_file(rel) or root_spec.match_file(f"{top}/{rel}"):
                continue
            out[str(p)] = f"{BUNDLE}/{top}/{rel}"
    return out


class CustomBuildHook(BuildHookInterface):
    def initialize(self, version: str, build_data: dict) -> None:
        if self.target_name != "wheel":
            return
        build_data["force_include"].update(bundle_files(Path(self.root)))

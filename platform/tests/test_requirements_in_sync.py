"""platform/requirements.txt must list exactly the dependencies of the f2dev package."""
from __future__ import annotations

import tomllib
from pathlib import Path

PLATFORM = Path(__file__).resolve().parents[1]
REPO = PLATFORM.parent


def _lines(path: Path) -> list[str]:
    return [l.strip() for l in path.read_text().splitlines() if l.strip() and not l.lstrip().startswith("#")]


def test_requirements_match_pyproject():
    deps = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["dependencies"]
    assert _lines(PLATFORM / "requirements.txt") == deps


def test_prerequisites_file_only_includes_the_main_list():
    assert _lines(PLATFORM / "cli" / "prerequisites" / "requirements.txt") == ["-r ../../requirements.txt"]

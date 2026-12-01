"""Thin wrappers kept for callers that want the prepare sequence in one place."""
from __future__ import annotations

from . import warehouse
from .project import Project


def prepare_project(project: Project) -> None:
    """Auth the warehouse, strip f2dq, install packages. Once per run."""
    warehouse.prepare()
    project.drop_quality_packages()
    project.deps()

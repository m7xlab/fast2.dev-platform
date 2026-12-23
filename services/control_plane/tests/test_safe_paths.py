"""Request-supplied names cannot leave their root directory."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.services.dbt_mgmt.project_manager import ProjectManager
from app.services.shared.paths import UnsafePathError, safe_join, safe_join_or_none, safe_name


@pytest.mark.parametrize("name", ["..", ".", "../x", "a/b", "", ".hidden", "a..b"])
def test_unsafe_names_are_rejected(name):
    with pytest.raises(UnsafePathError):
        safe_name(name)


@pytest.mark.parametrize("name", ["sales", "sales_mart", "Sales-2", "v1.2"])
def test_project_names_are_accepted(name):
    assert safe_name(name) == name


def test_join_stays_inside_root(tmp_path: Path):
    assert safe_join(tmp_path, "a", "b.txt") == tmp_path.resolve() / "a" / "b.txt"
    with pytest.raises(UnsafePathError):
        safe_join(tmp_path, "..", "etc")
    assert safe_join_or_none(tmp_path, "../../etc/passwd") is None


def test_symlink_out_of_root_is_rejected(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "root"
    root.mkdir()
    (root / "link").symlink_to(outside)
    assert safe_join_or_none(root, "link", "x") is None


def test_project_dir_rejects_parent_directory(tmp_path: Path):
    pm = ProjectManager.__new__(ProjectManager)
    pm.base_path = tmp_path
    assert pm._project_dir("sales") == (tmp_path / "dbt_projects" / "sales").resolve()
    with pytest.raises(UnsafePathError):
        pm._project_dir("..")


def test_project_console_escapes_html():
    from app.routers.dbt_projects import _render_dbt_project_console
    import inspect

    params = inspect.signature(_render_dbt_project_console).parameters
    kwargs = {k: None for k in params}
    kwargs.update(name='x"><script>alert(1)</script>', project_path="/p/<b>", compile_counter={})
    if "theme" in params:
        kwargs["theme"] = "light"
    page = _render_dbt_project_console(**kwargs)
    assert "<script>alert(1)" not in page and "&lt;script&gt;" in page and "<b>" not in page


def test_request_manifest_path_rejects_parent_directory():
    from app.services.catalog.registry import request_manifest_path

    assert request_manifest_path("sales").parts[-3:] == ("sales", "target", "manifest.json")
    with pytest.raises(UnsafePathError):
        request_manifest_path("..")

"""dbt_init templates seed f2dq when DATA_QUALITY is on."""
from __future__ import annotations

from pathlib import Path

import yaml

from app.services.dbt_init.project import _patch_dbt_project_yml


def test_packages_template_uses_f2dq_tarball_when_dq_enabled():
    from jinja2 import Environment, FileSystemLoader, select_autoescape

    from app.services.dbt_init.renderer import _TEMPLATES_DIR

    env = Environment(autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False), loader=FileSystemLoader(str(_TEMPLATES_DIR)))
    body = env.get_template("dbt_packages.yml.j2").render(data_quality_enabled=True)
    packages = yaml.safe_load(body)
    assert not any("git" in p for p in packages["packages"])
    tarballs = [p for p in packages["packages"] if "tarball" in p]
    assert tarballs, packages
    assert tarballs[0]["name"] == "f2dq"
    assert "dbt-f2dq/archive/refs/tags/v1.2.0.tar.gz" in tarballs[0]["tarball"]


def test_patch_dbt_project_yml_sets_f2dq_models(tmp_path: Path):
    project = tmp_path / "demo"
    project.mkdir()
    (project / "dbt_project.yml").write_text(
        "name: demo\nmodels:\n  demo:\n    +materialized: view\n",
        encoding="utf-8",
    )
    _patch_dbt_project_yml(
        project,
        {
            "dbt_project_name": "demo",
            "dbt_project_owner": "ops",
            "data_quality_enabled": True,
        },
    )
    doc = yaml.safe_load((project / "dbt_project.yml").read_text(encoding="utf-8"))
    assert doc["models"]["demo"]["+meta"]["f2dq_monitored"] is True
    assert "f2dq" in doc["models"]

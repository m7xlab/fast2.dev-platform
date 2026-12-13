"""Installs without a BI tool (data analysis platform 'none')."""
import subprocess
from pathlib import Path

import pytest
import yaml

PLATFORM_DIR = Path(__file__).resolve().parents[1]
WORKFLOW_TEMPLATES = PLATFORM_DIR / "charts/data_services_charts/argo_workflows/workflow_templates"
CONTROL_PLANE_TEMPLATE = PLATFORM_DIR / "charts/data_services_charts/data_control_plane/template_values.yaml.j2"


def _pipeline_tasks(bi_enabled):
    out = subprocess.run(
        ["helm", "template", "t", str(WORKFLOW_TEMPLATES), "--set", f"biEnabled={bi_enabled}"],
        check=True, capture_output=True, text=True,
    ).stdout
    tasks = {}
    for doc in yaml.safe_load_all(out):
        if not doc or doc.get("kind") != "WorkflowTemplate":
            continue
        for template in doc["spec"]["templates"]:
            for task in (template.get("dag") or {}).get("tasks", []):
                tasks[task["name"]] = task
    return tasks


@pytest.mark.parametrize("bi_enabled,expected", [("true", "'true' == 'true'"), ("false", "'false' == 'true'")])
def test_bi_sync_steps_follow_bi_enabled(bi_enabled, expected):
    tasks = _pipeline_tasks(bi_enabled)
    assert tasks["bi-validate"]["when"] == expected
    assert tasks["bi-deploy"]["when"] == expected


def test_no_pipeline_step_waits_on_bi_sync():
    for task in _pipeline_tasks("false").values():
        assert "bi-validate" not in str(task.get("depends", ""))
        assert "bi-deploy" not in str(task.get("depends", ""))


def _render_control_plane(analysis_enabled, mcp_hub_services="controlplane,superset,airflow"):
    from jinja2 import Environment, FileSystemLoader, Undefined, select_autoescape

    class _Blank(Undefined):
        def __str__(self):
            return ""

        def endswith(self, *_):
            return False

        def __getitem__(self, _):
            return self

    env = Environment(loader=FileSystemLoader(str(CONTROL_PLANE_TEMPLATE.parent)), undefined=_Blank,
                      autoescape=select_autoescape(default_for_string=False, default=False))
    text = env.get_template(CONTROL_PLANE_TEMPLATE.name).render(
        analysis_enabled=analysis_enabled, streaming_enabled="false", customer="acme", domain_name="example.com",
        data_model_repo_url="https://git.example.com/acme/data.git", finops={}, mcp_hub_services=mcp_hub_services,
    )
    return yaml.safe_load(text)


def test_control_plane_hides_analysis_without_bi():
    values = _render_control_plane("false")
    assert values["analysis"]["enabled"] is False
    assert values["iframeUrls"]["bi"] == ""


def test_control_plane_keeps_analysis_with_bi():
    values = _render_control_plane("true")
    assert values["analysis"]["enabled"] is True
    assert values["iframeUrls"]["bi"].startswith("https://bi.acme.example.com/")
    assert values["mcpHub"]["services"] == "controlplane,superset,airflow"

"""PR description builder: repo template fill, stored template, fallback."""
from pathlib import Path

from app.services.dbt_mgmt import pr_body

FIXTURE = Path(__file__).parent / "fixtures" / "pull_request_template.md"


def _ctx(kind="config_change"):
    return pr_body.PrContext(
        kind=kind,
        project="analytics_team",
        summary="Automated dbt project config change for `analytics_team`: `dbt_airflow_variables.yml`.",
        files=["analytics_team/dbt_airflow_variables.yml"],
        actor="jane",
        branch="cfg/analytics_team_x",
    )


def _passes_validator(body: str) -> bool:
    """Same rules as validate-pr-description.yml: summary >= 20 chars, >= 1 type ticked."""
    lines = body.splitlines()
    start = next(i for i, l in enumerate(lines) if "Summary" in l and l.startswith("#"))
    end = next(i for i in range(start + 1, len(lines)) if lines[i].strip() == "---")
    summary = [
        l.strip() for l in lines[start + 1:end]
        if l.strip() and not l.strip().startswith(("<!--", "#", "**Related Issues", "Closes #"))
    ]
    types_start = next(i for i, l in enumerate(lines) if "Type of Change" in l)
    types_end = next(i for i in range(types_start + 1, len(lines)) if lines[i].strip() == "---")
    ticked = sum("[x]" in l.lower() for l in lines[types_start:types_end])
    return len("".join("".join(summary).split())) >= 20 and ticked >= 1


def test_smart_fills_repo_template_and_passes_validator():
    out = pr_body.compose(_ctx(), mode="smart", stored_template=None, repo_template=FIXTURE.read_text())
    assert out.strategy == "repo_template"
    assert out.body.startswith(pr_body.MARKER)
    assert "- [x] ⚙️ Configuration change" in out.body
    assert out.body.count("[x]") == 1
    assert "analytics_team/dbt_airflow_variables.yml" in out.body
    assert _passes_validator(out.body)


def test_new_project_ticks_new_model_box():
    out = pr_body.compose(_ctx("new_project"), mode="smart", stored_template=None, repo_template=FIXTURE.read_text())
    assert "- [x] 🆕 New model(s)" in out.body


def test_smart_falls_back_when_repo_template_has_no_match():
    repo = "## What\n\nsomething\n"
    out = pr_body.compose(_ctx(), mode="smart", stored_template=None, repo_template=repo)
    assert out.strategy == "default"
    assert _passes_validator(out.body)


def test_default_template_passes_validator():
    out = pr_body.compose(_ctx(), mode="smart", stored_template=None, repo_template=None)
    assert out.strategy == "default"
    assert "- [x] ⚙️ Configuration change" in out.body
    assert _passes_validator(out.body)


def test_stored_mode_ignores_repo_template():
    stored = "Custom {project} on {branch}\n{files}\nliteral {braces} stay"
    out = pr_body.compose(_ctx(), mode="stored", stored_template=stored, repo_template=FIXTURE.read_text())
    assert out.strategy == "stored"
    assert "Custom analytics_team on cfg/analytics_team_x" in out.body
    assert "literal {braces} stay" in out.body


def test_render_failure_still_returns_a_body(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("bad template")

    monkeypatch.setattr(pr_body, "render_placeholders", boom)
    out = pr_body.compose(_ctx(), mode="stored", stored_template="x", repo_template=None)
    assert out.strategy == "fallback"
    assert out.warning and "bad template" in out.warning
    assert out.body.startswith(pr_body.MARKER)


def test_read_repo_template(tmp_path):
    assert pr_body.read_repo_template(tmp_path) is None
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "pull_request_template.md").write_text("## Summary\n")
    assert pr_body.read_repo_template(tmp_path) == "## Summary\n"

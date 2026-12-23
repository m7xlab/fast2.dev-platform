"""dbt Project Management API — staging, publish (branch+PR), rename, masking.

These tests run against a REAL local git "origin" (bare repo in tmp_path)
so the publish flow proves the Phase 1 defect fix end-to-end: the staged
edit is written AND committed in the same clone — the pushed branch
contains it.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from git import Repo

from app.config import settings
from app.deps import Principal
from app.security.keycloak import get_current_principal
from app.routers import dbt_manage
from app.services.dbt_mgmt import drafts as drafts_store
from app.services.dbt_mgmt.project_manager import ProjectManager

FIXTURES = Path(__file__).parent / "fixtures" / "carbid_faker_sales"

MGMT_GROUP = "Data Platform Services/Data_Project_Management"

ADMIN = Principal(
    sub="admin-sub",
    username="administrator",
    group_paths=[MGMT_GROUP, "Access Management/Administrators"],
    realm_roles=["consoleAdmin", "Admin"],
)
USER = Principal(
    sub="user-sub",
    username="svc-user",
    group_paths=[MGMT_GROUP, "Access Management/Users"],
    realm_roles=["User", "readwrite"],
)
VIEWER = Principal(
    sub="viewer-sub",
    username="svc-viewer",
    group_paths=[MGMT_GROUP, "Access Management/Viewers"],
    realm_roles=["Viewer"],
)

AIRFLOW_ROOT = "BASH_SECRETS_DBT_PRJ_CARBID_FAKER_SALES"


@pytest.fixture(autouse=True)
def _clean_drafts() -> None:
    """The drafts store is in-memory and shared — isolate every test."""
    drafts_store.clear_all()


class _Rows:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> "_Rows":
        return self

    def all(self) -> list[Any]:
        return self._rows


class _FakeDB:
    async def execute(self, _stmt: Any) -> _Rows:
        return _Rows([])


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[ProjectManager, Path]:
    """Local bare origin seeded with carbid_faker_sales + its manager."""
    for var in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(var, "seed")
    for var in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(var, "seed@local")
    bare = tmp_path / "origin.git"
    bare_repo = Repo.init(bare, bare=True)
    # Point the bare repo's HEAD at main (default is master).
    bare_repo.git.symbolic_ref("HEAD", "refs/heads/main")

    work = tmp_path / "seed"
    work.mkdir()
    shutil.copytree(FIXTURES, work / "carbid_faker_sales")
    repo = Repo.init(work)
    with repo.config_writer(config_level="repository") as cw:
        cw.set_value("user", "name", "seed")
        cw.set_value("user", "email", "seed@local")
    repo.git.add(A=True)
    repo.git.commit("-m", "seed carbid_faker_sales")
    repo.git.branch("-M", "main")
    repo.git.remote("add", "origin", str(bare))
    repo.git.push("origin", "main")

    monkeypatch.setattr(settings, "data_model_repo_url", str(bare))
    manager = ProjectManager(base_path=tmp_path / "mgr")
    return manager, bare


def _client(
    monkeypatch: pytest.MonkeyPatch, manager: ProjectManager, principal: Principal = ADMIN
) -> TestClient:
    app = FastAPI()
    app.include_router(dbt_manage.router)
    app.dependency_overrides[get_current_principal] = lambda: principal
    monkeypatch.setattr(dbt_manage, "_manager", lambda: manager)
    return TestClient(app)


def _branch_files(bare: Path, branch: str) -> dict[str, str]:
    """Files of ``branch`` in the bare origin (proves what was pushed)."""
    repo = Repo(bare)
    commit = repo.commit(branch)
    out: dict[str, str] = {}
    for blob in commit.tree.traverse():
        if blob.type == "blob":
            out[blob.path] = blob.data_stream.read().decode("utf-8")
    return out


# ---------------------------------------------------------------------------
# reads
# ---------------------------------------------------------------------------


def test_list_projects_enriched(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    resp = client.get("/api/dbt/manage/projects")
    assert resp.status_code == 200
    (project,) = resp.json()
    assert project["project_name"] == "carbid_faker_sales"
    assert project["owner"] == "GedasK"  # models.*.+meta.owner
    assert project["level"] == "PROD"
    assert project["features"]["airbyte_replication"] is True
    assert project["created_at"] and project["last_modified"]
    assert project["last_commit"]["subject"] == "seed carbid_faker_sales"


def test_summary_info_dags_files(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    resp = client.get("/api/dbt/manage/projects/carbid_faker_sales/summary")
    assert resp.status_code == 200
    body = resp.json()
    params = {row["parameter"]: row["value"] for row in body["info"]}
    assert params["Project level"] == "PROD"
    assert params["Owner"] == "GedasK"
    assert params["Airflow DAG"] == "bash_operator_carbid_faker_sales"
    assert params["Airflow DAG schedule interval"] == "@once"
    dag_ids = {d["dag_id"] for d in body["dags"]}
    assert "bash_operator_carbid_faker_sales_sales" in dag_ids
    files = {f["file_id"]: f for f in body["files"]}
    assert set(files) == {
        "dbt_project",
        "dbt_bouncer",
        "dynamic_dag_config",
        "packages",
        "profiles",
        "yamllint_config",
        "dbt_airflow_variables",
        "sqlfluff",
    }
    assert all(f["present"] for f in files.values())
    assert files["profiles"]["has_secrets"] is True
    assert files["dbt_airflow_variables"]["form"] == "params"
    assert files["dynamic_dag_config"]["form"] == "dags"


def test_summary_unknown_project_404(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    assert client.get("/api/dbt/manage/projects/ghost/summary").status_code == 404


# ---------------------------------------------------------------------------
# files: masking + staging
# ---------------------------------------------------------------------------


def test_profiles_secrets_never_in_response(env, monkeypatch):
    manager, bare = env
    # Put a credential into the repo copy of profiles.yml.
    seed = env[0].base_path / "dbt_projects" / "carbid_faker_sales" / "profiles.yml"
    raw = seed.read_text(encoding="utf-8")
    seed.write_text(
        raw.replace(
            "      method: oauth",
            "      method: service-account\n"
            "      keyfile_json: '{\"private_key\": \"SUPER-SECRET-VALUE\"}'",
        ),
        encoding="utf-8",
    )
    client = _client(monkeypatch, manager)
    resp = client.get("/api/dbt/manage/projects/carbid_faker_sales/files/profiles")
    assert resp.status_code == 200
    body = resp.json()
    assert "SUPER-SECRET-VALUE" not in resp.text
    assert body["raw_is_masked"] is True
    assert body["has_secrets"] is True
    assert body["secrets"]
    # Phase 2: editable via tri-state secret controls — still masked.
    assert body["editable"] is True
    assert body["form"] == "profiles"
    # The legacy profiles endpoint is masked too.
    resp2 = client.get("/api/dbt/manage/projects/carbid_faker_sales/profiles")
    assert "SUPER-SECRET-VALUE" not in resp2.text


def test_stage_patches_preserve_comments_and_diff(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    fh = client.get("/api/dbt/manage/projects/carbid_faker_sales/files/dbt_airflow_variables")
    sha = fh.json()["sha"]
    resp = client.put(
        "/api/dbt/manage/projects/carbid_faker_sales/files/dbt_airflow_variables",
        json={
            "patches": [{"path": [AIRFLOW_ROOT, "DAG_TAG"], "value": ["sales_v2"]}],
            "base_sha": sha,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["changed"] is True
    assert any(line.startswith("+") for line in body["diff"])

    drafts = client.get("/api/dbt/manage/projects/carbid_faker_sales/drafts").json()["drafts"]
    assert [d["filename"] for d in drafts] == ["dbt_airflow_variables.yml"]


def test_stage_raw_rejects_invalid_yaml(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    resp = client.put(
        "/api/dbt/manage/projects/carbid_faker_sales/files/dbt_project",
        json={"raw": "name: [unclosed"},
    )
    assert resp.status_code == 422


def test_stage_rejects_secret_patch(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    resp = client.put(
        "/api/dbt/manage/projects/carbid_faker_sales/files/profiles",
        json={"patches": [{"path": ["carbid_faker_sales", "outputs", "prod", "keyfile_json"], "value": "x"}]},
    )
    assert resp.status_code == 422


def test_stage_conflict_on_stale_base(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    resp = client.put(
        "/api/dbt/manage/projects/carbid_faker_sales/files/dbt_project",
        json={"raw": "name: x\n", "base_sha": "not-the-current-sha"},
    )
    assert resp.status_code == 409


def test_discard_draft(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    client.put(
        "/api/dbt/manage/projects/carbid_faker_sales/files/dbt_project",
        json={"raw": "name: carbid_faker_sales\n"},
    )
    resp = client.delete("/api/dbt/manage/projects/carbid_faker_sales/drafts/dbt_project")
    assert resp.json() == {"discarded": True}
    assert client.get("/api/dbt/manage/projects/carbid_faker_sales/drafts").json()["drafts"] == []


# ---------------------------------------------------------------------------
# validation — CI row shape
# ---------------------------------------------------------------------------


def test_validate_staged_file_ci_row_shape(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    resp = client.post(
        "/api/dbt/manage/projects/carbid_faker_sales/validate",
        json={"file_id": "dbt_airflow_variables"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["file"] == "dbt_airflow_variables.yml"
    assert set(body) >= {"ok", "findings", "error_count", "warning_count"}
    for finding in body["findings"]:
        assert set(finding) == {"file", "loc", "level", "rule", "message"}


def test_validate_reports_yaml_errors(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    # Content that PARSES but trips the project's own yamllint config
    # (``empty-values: level: error``): a key with no value.
    fh = client.get("/api/dbt/manage/projects/carbid_faker_sales/files/packages")
    sha = fh.json()["sha"]
    bad = "packages:\n- package:\n"
    put = client.put(
        "/api/dbt/manage/projects/carbid_faker_sales/files/packages",
        json={"raw": bad, "base_sha": sha},
    )
    assert put.status_code == 200, put.text
    body = client.post(
        "/api/dbt/manage/projects/carbid_faker_sales/validate",
        json={"file_id": "packages"},
    ).json()
    assert body["error_count"] >= 1
    assert body["ok"] is False


# ---------------------------------------------------------------------------
# publish — branch + PR, write/commit consistency (defect fix proof)
# ---------------------------------------------------------------------------


def test_publish_pushes_branch_with_staged_edit(env, monkeypatch):
    manager, bare = env
    client = _client(monkeypatch, manager)
    fh = client.get("/api/dbt/manage/projects/carbid_faker_sales/files/dbt_project")
    sha = fh.json()["sha"]
    client.put(
        "/api/dbt/manage/projects/carbid_faker_sales/files/dbt_project",
        json={
            "patches": [
                {"path": ["models", "carbid_faker_sales", "+meta", "owner"], "value": "NewOwner"}
            ],
            "base_sha": sha,
        },
    )
    resp = client.post(
        "/api/dbt/manage/projects/carbid_faker_sales/publish",
        json={"branch": "cfg/test_1", "message": "config: set owner"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["published"] is True
    assert body["branch"] == "cfg/test_1"
    assert body["branch_url"].endswith("/tree/cfg/test_1")

    # THE defect-fix proof: the pushed branch contains the staged edit...
    pushed = _branch_files(bare, "cfg/test_1")
    content = pushed["carbid_faker_sales/dbt_project.yml"]
    assert "owner: NewOwner" in content
    # ...and the comment blocks survived the whole way through git.
    assert "# Name your project!" in content
    assert "# CI retrigger: drop leftover e2e target datasets after success." in content

    # Drafts are cleared after publish.
    assert client.get("/api/dbt/manage/projects/carbid_faker_sales/drafts").json()["drafts"] == []


def test_publish_rejects_stale_drafts(env, monkeypatch):
    manager, bare = env
    client = _client(monkeypatch, manager)
    fh = client.get("/api/dbt/manage/projects/carbid_faker_sales/files/dbt_airflow_variables")
    sha = fh.json()["sha"]
    client.put(
        "/api/dbt/manage/projects/carbid_faker_sales/files/dbt_airflow_variables",
        json={"patches": [{"path": [AIRFLOW_ROOT, "DAG_TAG"], "value": ["x"]}], "base_sha": sha},
    )
    # Someone else lands a change on main first.
    seed = Repo(manager.base_path / "dbt_projects")
    target = manager.base_path / "dbt_projects" / "carbid_faker_sales" / "dbt_airflow_variables.yml"
    target.write_text(target.read_text(encoding="utf-8") + "\n# landed first\n", encoding="utf-8")
    seed.git.add(A=True)
    seed.git.commit("-m", "other change")
    seed.git.push("origin", "main")

    resp = client.post(
        "/api/dbt/manage/projects/carbid_faker_sales/publish",
        json={"branch": "cfg/late", "message": "too late"},
    )
    assert resp.status_code == 409


def test_publish_without_drafts_422(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    resp = client.post("/api/dbt/manage/projects/carbid_faker_sales/publish", json={})
    assert resp.status_code == 422


def test_publish_rejects_unsafe_branch(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    client.put(
        "/api/dbt/manage/projects/carbid_faker_sales/files/dbt_project",
        json={"raw": "name: carbid_faker_sales\nversion: '1.0.0'\n"},
    )
    resp = client.post(
        "/api/dbt/manage/projects/carbid_faker_sales/publish",
        json={"branch": "../evil"},
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# rename — branch + PR with the 3-part rewrite
# ---------------------------------------------------------------------------


def test_rename_endpoint_move_semantics(env, monkeypatch):
    manager, bare = env
    client = _client(monkeypatch, manager)
    resp = client.post(
        "/api/dbt/manage/projects/carbid_faker_sales/rename",
        json={"new_name": "renamed_sales", "create_pr": False},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "renamed"
    assert body["new_name"] == "renamed_sales"
    branch = body["branch_name"]

    pushed = _branch_files(bare, branch)
    assert "renamed_sales/dbt_project.yml" in pushed
    assert "carbid_faker_sales/dbt_project.yml" not in pushed  # move semantics
    doc = pushed["renamed_sales/dbt_project.yml"]
    assert "name: renamed_sales" in doc
    assert "profile: renamed_sales" in doc
    assert "renamed_sales:" in pushed["renamed_sales/profiles.yml"]
    # Phase 2 — DAG ids embedding the old name follow the rename.
    assert "bash_operator_renamed_sales_sales" in pushed["renamed_sales/dynamic_dag_config.yml"]
    assert "bash_operator_carbid_faker_sales" not in pushed["renamed_sales/dynamic_dag_config.yml"]


def test_rename_endpoint_keep_original(env, monkeypatch):
    manager, bare = env
    client = _client(monkeypatch, manager)
    resp = client.post(
        "/api/dbt/manage/projects/carbid_faker_sales/rename",
        json={"new_name": "copy_sales", "keep_original": True, "create_pr": False},
    )
    assert resp.status_code == 200
    pushed = _branch_files(bare, resp.json()["branch_name"])
    assert "carbid_faker_sales/dbt_project.yml" in pushed
    assert "copy_sales/dbt_project.yml" in pushed


def test_rename_endpoint_rejects_traversal(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    resp = client.post(
        "/api/dbt/manage/projects/carbid_faker_sales/rename",
        json={"new_name": "../escape"},
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Phase 2 — tri-state secrets (keep / replace / clear), leak-proof diffs
# ---------------------------------------------------------------------------


def test_secret_replace_and_clear_never_leak(env, monkeypatch):
    """Write-only secrets: the value lands in git but NEVER in any response."""
    manager, bare = env
    client = _client(monkeypatch, manager)
    fh = client.get("/api/dbt/manage/projects/carbid_faker_sales/files/profiles")
    sha = fh.json()["sha"]

    resp = client.put(
        "/api/dbt/manage/projects/carbid_faker_sales/files/profiles",
        json={
            "patches": [{"path": ["carbid_faker_sales", "outputs", "prod", "threads"], "value": 42}],
            "secrets": [
                {
                    "path": ["carbid_faker_sales", "outputs", "prod", "keyfile_json"],
                    "action": "replace",
                    "value": '{"private_key": "NEW-SUPER-SECRET-VALUE"}',
                },
                {"path": ["carbid_faker_sales", "outputs", "test", "token"], "action": "keep"},
            ],
            "base_sha": sha,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "NEW-SUPER-SECRET-VALUE" not in resp.text
    diff_text = "\n".join(body["diff"])
    assert "keyfile_json: ***MASKED***" in diff_text
    assert "threads: 42" in diff_text

    # Draft list diff is masked too.
    drafts = client.get("/api/dbt/manage/projects/carbid_faker_sales/drafts").json()["drafts"]
    assert "NEW-SUPER-SECRET-VALUE" not in json.dumps(drafts)

    # GET file shows the credential masked, never the value.
    fh2 = client.get("/api/dbt/manage/projects/carbid_faker_sales/files/profiles")
    assert "NEW-SUPER-SECRET-VALUE" not in fh2.text
    assert fh2.json()["raw_is_masked"] is True

    # Clear is the third state — removes the credential outright.
    resp2 = client.put(
        "/api/dbt/manage/projects/carbid_faker_sales/files/profiles",
        json={
            "secrets": [
                {
                    "path": ["carbid_faker_sales", "outputs", "prod", "keyfile_json"],
                    "action": "clear",
                }
            ],
        },
    )
    assert resp2.status_code == 200
    assert "NEW-SUPER-SECRET-VALUE" not in resp2.text

    # Publish writes the real values to git (write-only path works end-to-end),
    # while every API artefact stayed masked.
    resp3 = client.put(
        "/api/dbt/manage/projects/carbid_faker_sales/files/profiles",
        json={
            "secrets": [
                {
                    "path": ["carbid_faker_sales", "outputs", "prod", "password"],
                    "action": "replace",
                    "value": "GIT-ONLY-SECRET-VALUE",
                }
            ],
        },
    )
    assert resp3.status_code == 200
    resp4 = client.post(
        "/api/dbt/manage/projects/carbid_faker_sales/publish",
        json={"branch": "cfg/secret_1", "message": "config: rotate credentials"},
    )
    assert resp4.status_code == 200
    assert "GIT-ONLY-SECRET-VALUE" not in resp4.text
    pushed = _branch_files(bare, "cfg/secret_1")
    assert "GIT-ONLY-SECRET-VALUE" in pushed["carbid_faker_sales/profiles.yml"]


def test_secret_ops_rejected_on_non_secret_file(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    resp = client.put(
        "/api/dbt/manage/projects/carbid_faker_sales/files/dbt_project",
        json={"secrets": [{"path": ["vars", "token"], "action": "clear"}]},
    )
    assert resp.status_code == 422


def test_secret_replace_requires_value(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    resp = client.put(
        "/api/dbt/manage/projects/carbid_faker_sales/files/profiles",
        json={
            "secrets": [
                {"path": ["carbid_faker_sales", "outputs", "prod", "token"], "action": "replace"}
            ]
        },
    )
    assert resp.status_code == 422


def test_raw_mode_rejected_on_secret_file(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    resp = client.put(
        "/api/dbt/manage/projects/carbid_faker_sales/files/profiles",
        json={"raw": "carbid_faker_sales: {}\n"},
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Phase 2 — durable drafts (survive a pod restart)
# ---------------------------------------------------------------------------


class _FakeDraftPersistence:
    """Dict-backed stand-in for control_plane.dbt_drafts."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str, str], dict[str, Any]] = {}

    async def load(self, project: str, actor: str):
        return [
            dict(r)
            for (p, a, _f), r in self.rows.items()
            if p == project and a == actor
        ]

    async def save(self, project: str, actor: str, draft) -> None:
        self.rows[(project, actor, draft.file_id)] = {
            "file_id": draft.file_id,
            "filename": draft.filename,
            "content": draft.content,
            "base_sha": draft.base_sha,
            "mode": draft.mode,
            "updated_at": draft.updated_at,
        }

    async def delete(self, project: str, actor: str, file_id: str) -> None:
        self.rows.pop((project, actor, file_id), None)

    async def purge(self, project: str, actor: str) -> None:
        for key in [k for k in self.rows if k[0] == project and k[1] == actor]:
            del self.rows[key]


def test_drafts_survive_simulated_restart(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    backend = _FakeDraftPersistence()
    drafts_store.set_persistence(backend)
    try:
        fh = client.get("/api/dbt/manage/projects/carbid_faker_sales/files/dbt_project")
        sha = fh.json()["sha"]
        client.put(
            "/api/dbt/manage/projects/carbid_faker_sales/files/dbt_project",
            json={
                "patches": [
                    {"path": ["models", "carbid_faker_sales", "+meta", "owner"], "value": "Restarted"}
                ],
                "base_sha": sha,
            },
        )
        assert len(backend.rows) == 1

        drafts_store.clear_all()  # ← simulated pod restart (memory wiped)
        drafts = client.get("/api/dbt/manage/projects/carbid_faker_sales/drafts").json()["drafts"]
        assert [d["file_id"] for d in drafts] == ["dbt_project"]
        assert any("Restarted" in line for line in drafts[0]["diff"])

        # Discarding is durable too.
        client.delete("/api/dbt/manage/projects/carbid_faker_sales/drafts/dbt_project")
        drafts_store.clear_all()
        drafts2 = client.get("/api/dbt/manage/projects/carbid_faker_sales/drafts").json()["drafts"]
        assert drafts2 == []
    finally:
        drafts_store.set_persistence(None)


# ---------------------------------------------------------------------------
# Phase 2 — validation summary (badges)
# ---------------------------------------------------------------------------


def test_validation_summary_badges(env, monkeypatch):
    manager, _ = env
    client = _client(monkeypatch, manager)
    resp = client.get("/api/dbt/manage/projects/carbid_faker_sales/validation-summary")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] in ("clean", "warnings", "error")
    assert set(body["files"]) == {s.file_id for s in __import__(
        "app.services.dbt_mgmt.config_files", fromlist=["SPECS"]
    ).SPECS}
    resp2 = client.get("/api/dbt/manage/projects/validation-summary")
    assert resp2.status_code == 200
    assert "carbid_faker_sales" in resp2.json()["projects"]


def test_publish_refuses_the_default_branch(env, monkeypatch):
    manager, bare = env
    client = _client(monkeypatch, manager)
    fh = client.get("/api/dbt/manage/projects/carbid_faker_sales/files/dbt_project")
    client.put(
        "/api/dbt/manage/projects/carbid_faker_sales/files/dbt_project",
        json={"patches": [{"path": ["models", "carbid_faker_sales", "+meta", "owner"], "value": "X"}], "base_sha": fh.json()["sha"]},
    )
    before = _branch_files(bare, "main")
    resp = client.post("/api/dbt/manage/projects/carbid_faker_sales/publish", json={"branch": "main", "message": "x"})
    assert resp.status_code == 409
    assert _branch_files(bare, "main") == before

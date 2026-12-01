from fast2dev_ci.gitops import Changes, _dag_clone_args, detect, is_relevant


def test_is_relevant_filters_noise():
    assert is_relevant("ivdrive/models/a.sql")
    assert not is_relevant("README.md")
    assert not is_relevant(".github/workflows/argo-workflows.yml")
    assert not is_relevant("ivdrive/target/manifest.json")
    assert not is_relevant("ivdrive/dbt_packages/x/y.sql")


def _commit(repo, git, files, msg):
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    git("add", "-A")
    git("commit", "-q", "-m", msg)
    return git("rev-parse", "HEAD")


def test_detect_push_diff(git_repo):
    repo, git = git_repo
    first = _commit(repo, git, {"ivdrive/dbt_project.yml": "name: ivdrive", "shop/dbt_project.yml": "name: shop",
                                "README.md": "x"}, "init")
    second = _commit(repo, git, {"shop/models/a.sql": "select 1", "README.md": "y", "notes/x.txt": "z"}, "change")
    changes = detect(repo, "main", second, before_sha=first)
    assert changes.projects == ["shop"]
    assert changes.files == ["notes/x.txt", "shop/models/a.sql"]
    assert changes.files_for("shop") == ["shop/models/a.sql"]


def test_detect_new_branch_falls_back_to_commit(git_repo):
    repo, git = git_repo
    sha = _commit(repo, git, {"ivdrive/dbt_project.yml": "name: ivdrive"}, "init")
    changes = detect(repo, "branch", sha, before_sha="0" * 40)
    assert changes.projects == ["ivdrive"]


def test_detect_all_projects(git_repo):
    repo, git = git_repo
    sha = _commit(repo, git, {"a/dbt_project.yml": "name: a", "b/dbt_project.yml": "name: b"}, "init")
    assert detect(repo, "main", sha, all_projects=True).projects == ["a", "b"]


def test_changes_roundtrip(tmp_path):
    Changes(mode="pr", revision="r", base="b", files=["a/x.sql"], projects=["a"]).save(tmp_path)
    assert Changes.load(tmp_path).projects == ["a"]


def test_dag_clone_https_strips_token_from_url(monkeypatch):
    monkeypatch.setenv("GIT_PROVIDER", "github")
    monkeypatch.delenv("PRIVATE_ACCESS_TOKEN", raising=False)
    url, env = _dag_clone_args("https://ghp_exampletoken@github.com/acme/dags.git", {})
    assert "ghp_exampletoken" not in url
    assert url.startswith("https://x-access-token@github.com/")
    assert env["PRIVATE_ACCESS_TOKEN"] == "ghp_exampletoken"
    assert "GIT_ASKPASS" in env


def test_dag_clone_https_prefers_env_token(monkeypatch):
    monkeypatch.setenv("GIT_PROVIDER", "github")
    monkeypatch.setenv("PRIVATE_ACCESS_TOKEN", "from-env")
    url, env = _dag_clone_args("https://github.com/acme/dags.git", {"GIT_SSH_COMMAND": "ssh"})
    assert url == "https://x-access-token@github.com/acme/dags.git"
    assert env["PRIVATE_ACCESS_TOKEN"] == "from-env"
    assert env["GIT_SSH_COMMAND"] == "ssh"

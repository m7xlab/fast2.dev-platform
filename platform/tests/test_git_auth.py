"""The installer authenticates its own git commands without touching the operator's git or SSH setup."""
import base64
import subprocess

import pytest

from cli import restore
from utils import git_auth
from utils import infrastructure_deployment_operator as ido
from utils.customer_data_platform_repository_operator import CustomerDataPlatformRepositoryOperator

TOKEN = "tok-123456"


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    return home


def _header(provider):
    user = git_auth.token_username(provider)
    return "Authorization: Basic " + base64.b64encode(f"{user}:{TOKEN}".encode()).decode()


@pytest.mark.parametrize("provider,user", [
    ("github", "x-access-token"), ("gitlab", "oauth2"), ("gitea", "oauth2"),
    ("bitbucket", "x-token-auth"), ("fast2dev", "oauth2"), (None, "oauth2"),
])
def test_token_username_per_provider(provider, user):
    assert git_auth.token_username(provider) == user


@pytest.mark.parametrize("url,expected", [
    ("git@github.com:acme/data.git", "https://github.com/acme/data.git"),
    ("ssh://git@gitea.acme.io/acme/data.git", "https://gitea.acme.io/acme/data.git"),
    ("https://oauth2:secret@gitlab.com/acme/data.git", "https://gitlab.com/acme/data.git"),
    ("https://git.acme.io:8443/acme/data.git", "https://git.acme.io:8443/acme/data.git"),
])
def test_https_url_has_no_credentials(url, expected):
    assert git_auth.https_url(url) == expected


def test_detect_provider():
    assert git_auth.detect_provider("https://github.com/a/b") == "github"
    assert git_auth.detect_provider("git@bitbucket.org:a/b.git") == "bitbucket"
    assert git_auth.detect_provider("https://git.acme.io/a/b") is None


def test_git_reads_token_only_from_command_environment(home):
    env = git_auth.token_env("https://gitea.acme.io/acme/data.git", TOKEN, "gitea")

    def git(*args):
        return subprocess.run(["git", *args], env=env, cwd=home, capture_output=True, text=True)

    header = git("config", "--get-urlmatch", "http.extraHeader", "https://gitea.acme.io/acme/data.git")
    other_host = git("config", "--get-urlmatch", "http.extraHeader", "https://git.example.org/acme/data.git")
    helpers = git("config", "--get-all", "credential.helper").stdout.split("\n")

    assert header.stdout.strip() == _header("gitea")
    assert _header("gitea") not in other_host.stdout
    assert helpers[-2] == ""  # an empty value last resets every helper from system/global config
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert list(home.iterdir()) == []


def test_token_is_never_sent_over_plain_http():
    with pytest.raises(ValueError, match="non-HTTPS"):
        git_auth.token_env("http://gitea.internal/acme/data.git", TOKEN, "gitea")


def test_token_env_drops_git_trace_variables():
    env = git_auth.token_env("https://gitlab.com/a/b", TOKEN, "gitlab",
                             base={"GIT_TRACE": "1", "GIT_TRACE_CURL": "1", "GIT_CURL_VERBOSE": "1",
                                   "GIT_TRACE2_EVENT": "/tmp/t", "GIT_TRACE_PACKET": "1", "PATH": "/usr/bin"})
    assert not [k for k in env if k.startswith("GIT_TRACE") or k == "GIT_CURL_VERBOSE"]
    assert env["PATH"] == "/usr/bin"


def test_token_env_keeps_existing_command_config():
    env = git_auth.token_env("https://gitlab.com/a/b", TOKEN, "gitlab",
                             base={"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.askPass",
                                   "GIT_CONFIG_VALUE_0": ""})
    assert env["GIT_CONFIG_COUNT"] == "3"
    assert env["GIT_CONFIG_KEY_0"] == "core.askPass"
    assert env["GIT_CONFIG_KEY_1"] == "credential.helper"


def _repo_operator(tmp_path, provider="gitea"):
    op = object.__new__(CustomerDataPlatformRepositoryOperator)
    op.customer = "acme"
    op.git_provider = provider
    op.repo_authentication = "access_token"
    op.dry_run = False
    op.data_orchestrator_repo_url = "https://gitea.acme.io/acme/orchestrator.git"
    op.data_model_repo_url = "git@gitea.acme.io:acme/model.git"
    op.global_access_token = TOKEN
    op.data_orchestrator_repo_access_token = None
    op.data_model_repo_access_token = None
    op.temp_dir = str(tmp_path)
    return op


def test_repository_operator_clone_and_push_use_command_env(home, tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs.get("env")))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    op = _repo_operator(tmp_path)
    op._setup_access_token()
    monkeypatch.setattr(subprocess, "run", fake_run)
    op._clone_repository(op.data_model_repo_url, str(tmp_path / "model"), "data_model")

    clone_cmd, env = calls[0]
    assert clone_cmd[:2] == ["git", "clone"]
    assert clone_cmd[2] == "https://gitea.acme.io/acme/model.git"
    assert TOKEN not in " ".join(clone_cmd)
    assert env["GIT_CONFIG_VALUE_1"] == _header("gitea")
    assert op._git_env("data_orchestrator")["GIT_CONFIG_VALUE_1"] == _header("gitea")
    assert list(home.iterdir()) == []


def test_repository_operator_requires_a_token(tmp_path):
    op = _repo_operator(tmp_path)
    op.global_access_token = None
    with pytest.raises(ValueError):
        op._setup_access_token()


def test_deploy_keys_do_not_get_token_env(tmp_path):
    op = _repo_operator(tmp_path)
    op.repo_authentication = "deploy_keys"
    assert op._git_env("data_model") is None


def test_git_manager_clone_and_push(home, tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs.get("env")))
        if cmd[:2] == ["git", "status"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=b" M a\n", stderr=b"")
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    gm = ido.GitManager("https://github.com/acme/deploy.git", TOKEN, "github", str(tmp_path / "w"))
    gm.clone_repository()
    assert gm.commit_and_push("msg") is True

    clone_cmd, clone_env = calls[0]
    push_cmd, push_env = [c for c in calls if c[0][:2] == ["git", "push"]][0]
    assert clone_cmd[2] == "https://github.com/acme/deploy.git"
    assert clone_env["GIT_CONFIG_VALUE_1"] == _header("github")
    assert push_env["GIT_CONFIG_VALUE_1"] == _header("github")
    assert list(home.iterdir()) == []


def test_git_manager_error_never_contains_token(tmp_path, monkeypatch):
    def fake_run(cmd, **kwargs):
        raise subprocess.CalledProcessError(128, cmd, stderr=f"fatal: bad token {TOKEN}".encode())

    monkeypatch.setattr(subprocess, "run", fake_run)
    gm = ido.GitManager("https://gitlab.com/acme/deploy.git", TOKEN, "gitlab", str(tmp_path / "w"))
    with pytest.raises(ido.GitError) as err:
        gm.clone_repository()
    assert TOKEN not in str(err.value)


def test_git_manager_has_no_ssh_or_global_config_paths():
    assert not hasattr(ido.GitManager, "_setup_ssh_key")
    assert not hasattr(ido.GitManager, "_git_clone_with_basic_auth")


def test_restore_clone_uses_command_env(home, tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs.get("env")))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    restore.clone("https://bitbucket.org/acme/deploy.git", tmp_path / "r", TOKEN)

    cmd, env = calls[0]
    assert TOKEN not in " ".join(cmd)
    assert env["GIT_CONFIG_VALUE_1"] == _header("bitbucket")
    assert list(home.iterdir()) == []

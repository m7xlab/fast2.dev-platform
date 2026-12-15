import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

CODE_SERVER = Path(__file__).resolve().parents[2] / "services/modeling/code-server"
SCRIPT = CODE_SERVER / "init/merge_vscode_settings.py"
SETTINGS = CODE_SERVER / "settings"

spec = importlib.util.spec_from_file_location("merge_vscode_settings", SCRIPT)
mvs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mvs)

REQUIRED = {"dbt.profilesDirOverride": ".dbt", "terminal.integrated.env.linux": {"PATH": "/p", "DBT_PROFILES_DIR": "./.dbt"}}
DEFAULTS = {"git.autofetch": True, "window.autoDetectColorScheme": True, "workbench.preferredDarkColorTheme": "Default Dark Modern"}


def run(tmp_path, user_text=None, defaults=DEFAULTS, state=None):
    user, req, dflt, st = (tmp_path / n for n in ("settings.json", "required.json", "defaults.json", "state.json"))
    req.write_text(json.dumps(REQUIRED))
    dflt.write_text(json.dumps(defaults))
    if user_text is not None:
        user.write_text(user_text)
    if state is not None:
        st.write_text(json.dumps(state))
    rc = mvs.main(["x", "settings", str(user), str(req), str(dflt), str(st)])
    return rc, user


def test_first_start_gets_required_and_defaults(tmp_path):
    rc, user = run(tmp_path)
    assert rc == 0
    assert json.loads(user.read_text()) == {**DEFAULTS, **REQUIRED}


def test_user_changes_survive_a_restart(tmp_path):
    run(tmp_path)
    data = json.loads((tmp_path / "settings.json").read_text())
    data.update({"workbench.preferredDarkColorTheme": "Default Dark+", "editor.fontSize": 15, "git.autofetch": False})
    rc, user = run(tmp_path, json.dumps(data))
    after = json.loads(user.read_text())
    assert after["workbench.preferredDarkColorTheme"] == "Default Dark+"
    assert after["editor.fontSize"] == 15
    assert after["git.autofetch"] is False


def test_required_settings_win_and_keep_users_extra_env(tmp_path):
    user_text = json.dumps({"dbt.profilesDirOverride": "x", "terminal.integrated.env.linux": {"PATH": "/mine", "MY_VAR": "1"}})
    _, user = run(tmp_path, user_text, state=DEFAULTS)
    after = json.loads(user.read_text())
    assert after["dbt.profilesDirOverride"] == ".dbt"
    assert after["terminal.integrated.env.linux"] == {"PATH": "/p", "DBT_PROFILES_DIR": "./.dbt", "MY_VAR": "1"}


def test_removed_default_stays_removed(tmp_path):
    _, user = run(tmp_path, json.dumps(REQUIRED), state=DEFAULTS)
    assert "git.autofetch" not in json.loads(user.read_text())


def test_changed_default_reaches_users_who_kept_the_old_one(tmp_path):
    old = {**DEFAULTS, "git.autofetch": True}
    new = {**DEFAULTS, "git.autofetch": False}
    _, user = run(tmp_path, json.dumps({**old, **REQUIRED}), defaults=new, state=old)
    assert json.loads(user.read_text())["git.autofetch"] is False
    _, user = run(tmp_path, json.dumps({**old, "git.autofetch": "custom", **REQUIRED}), defaults=new, state=old)
    assert json.loads(user.read_text())["git.autofetch"] == "custom"


def test_existing_settings_without_state_are_kept(tmp_path):
    _, user = run(tmp_path, json.dumps({"git.autofetch": False}))
    after = json.loads(user.read_text())
    assert after["git.autofetch"] is False
    assert after["window.autoDetectColorScheme"] is True


@pytest.mark.parametrize("theme,slot", [
    ("Default Dark+", "workbench.preferredDarkColorTheme"),
    ("Solarized Light", "workbench.preferredLightColorTheme"),
])
def test_theme_chosen_before_auto_detect_is_carried_over(tmp_path, theme, slot):
    _, user = run(tmp_path, json.dumps({"workbench.colorTheme": theme}))
    assert json.loads(user.read_text())[slot] == theme


def test_settings_with_comments_are_read_and_kept_when_nothing_changes(tmp_path):
    text = '{\n  // my font\n  "editor.fontSize": 14, /* keep */\n  "url": "http://x//y",\n}\n'
    run(tmp_path, text)
    merged = (tmp_path / "settings.json").read_text()
    assert "// my font" in merged and "/* keep */" in merged
    assert json.loads(mvs.strip_jsonc(merged))["url"] == "http://x//y"
    rc, user = run(tmp_path, merged)
    assert rc == 0 and user.read_text() == merged


@pytest.mark.parametrize("text", [
    '{"a": 1, // note\n}',
    '{"a": [1, 2, /* x */ ], }',
    '{"a": "x, }", "b": "// not a comment",}',
])
def test_trailing_commas_next_to_comments(text):
    data = json.loads(mvs.strip_jsonc(text))
    assert data["a"] in (1, [1, 2], "x, }")


def test_comments_survive_when_a_default_is_added(tmp_path):
    text = '{\n  // my font\n  "editor.fontSize": 14,\n  /* team */ "git.autofetch": false, // off\n}\n'
    _, user = run(tmp_path, text, state={"git.autofetch": True})
    after = user.read_text()
    assert "// my font" in after and "/* team */" in after and "// off" in after
    data = json.loads(mvs.strip_jsonc(after))
    assert data["editor.fontSize"] == 14 and data["git.autofetch"] is False
    assert data["window.autoDetectColorScheme"] is True
    assert data["terminal.integrated.env.linux"]["PATH"] == "/p"


@pytest.mark.parametrize("text,old,new", [
    ("{}", {}, {"a": 1}),
    ("{\n  // only a comment\n}", {}, {"a": {"b": [1, 2]}}),
    ('{"a": 1, "b": {"c": 2}, // c\n "d": "x,}"}', {"a": 1, "b": {"c": 2}, "d": "x,}"}, {"a": 1, "b": {"c": 3}, "d": "x,}", "e": True}),
    ('{"a": [1, {"x": "]"}], }', {"a": [1, {"x": "]"}]}, {"a": [2], "z": None}),
])
def test_patch_jsonc_edits_only_changed_keys(text, old, new):
    out = mvs.patch_jsonc(text, old, new)
    assert json.loads(mvs.strip_jsonc(out)) == new
    if "// " in text:
        assert "// " in out


def test_workspace_settings_created_then_branch_updated(tmp_path):
    path = tmp_path / ".vscode/settings.json"
    template = SETTINGS / "vscode_settings.json"
    assert mvs.main(["x", "workspace", str(path), str(template), "dev_main"]) == 0
    data = json.loads(path.read_text())
    assert data["terminal.integrated.env.linux"]["GIT_BRANCH"] == "dev_main"
    assert data["dbt.profilesDirOverride"] == json.loads(template.read_text())["dbt.profilesDirOverride"]
    path.write_text('{\n  // mine\n  "editor.rulers": [80],\n  "terminal.integrated.env.linux": {"GIT_BRANCH": "dev_main", "X": "1"},\n}\n')
    branch = 'dev_feat"x" , .other = "y'
    assert mvs.main(["x", "workspace", str(path), str(template), branch]) == 0
    text = path.read_text()
    data = json.loads(mvs.strip_jsonc(text))
    assert "// mine" in text
    assert data["terminal.integrated.env.linux"] == {"GIT_BRANCH": branch, "X": "1"}
    assert data["editor.rulers"] == [80] and "other" not in data


def test_workspace_settings_unreadable_are_left_alone(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{ broken")
    assert mvs.main(["x", "workspace", str(path), str(SETTINGS / "vscode_settings.json"), "dev_x"]) == 1
    assert path.read_text() == "{ broken"


def test_rewritten_files_keep_their_mode(tmp_path):
    user = tmp_path / "settings.json"
    user.write_text("{}")
    user.chmod(0o640)
    run(tmp_path, "{}")
    assert user.stat().st_mode & 0o777 == 0o640
    created = tmp_path / "new" / "settings.json"
    mvs.write_text(str(created), "{}")
    assert created.stat().st_mode & 0o777 == 0o600


def test_workspace_without_template_writes_nothing(tmp_path):
    path = tmp_path / ".vscode/settings.json"
    assert mvs.main(["x", "workspace", str(path), str(tmp_path / "missing.json"), "dev_x"]) == 1
    assert not path.exists()


def test_unreadable_settings_are_left_alone(tmp_path):
    rc, user = run(tmp_path, "{ not json")
    assert rc == 1
    assert user.read_text() == "{ not json"


def test_tasks_keep_users_own_tasks(tmp_path):
    platform = json.loads((SETTINGS / "tasks.json").read_text())
    label = platform["tasks"][0]["label"]
    user = tmp_path / "tasks.json"
    user.write_text(json.dumps({"version": "2.0.0", "tasks": [{"label": label, "command": "old"}, {"label": "mine", "command": "make"}]}))
    state = tmp_path / "tasks-state.json"
    assert mvs.main(["x", "tasks", str(user), str(SETTINGS / "tasks.json"), str(state)]) == 0
    tasks = json.loads(user.read_text())["tasks"]
    assert [t["label"] for t in tasks] == [label, "mine"]
    assert tasks[0] == platform["tasks"][0]
    assert json.loads(state.read_text()) == {"labels": [label]}


def test_renamed_platform_task_does_not_linger(tmp_path):
    user = {"version": "2.0.0", "tasks": [{"label": "old-platform"}, {"label": "mine"}]}
    platform = {"version": "2.0.0", "tasks": [{"label": "new-platform"}]}
    merged = mvs.merge_tasks(user, platform, ["old-platform"])
    assert [t["label"] for t in merged["tasks"]] == ["new-platform", "mine"]
    merged = mvs.merge_tasks(user, platform, [])
    assert [t["label"] for t in merged["tasks"]] == ["new-platform", "old-platform", "mine"]


def _exclude_block() -> str:
    script = (CODE_SERVER / "init/user_vscode_configuration.sh").read_text()
    start = script.index("    # Keep this project's generated IDE folders")
    end = script.index("    fi\n", script.index("git_exclude=$(", start)) + len("    fi\n")
    return script[start:end]


@pytest.mark.parametrize("project", ["", "projects/sales"])
def test_git_exclude_is_anchored_to_the_project(tmp_path, project):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    workdir = tmp_path / project
    workdir.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        subprocess.run(["sh", "-c", _exclude_block()], cwd=workdir, check=True)
    prefix = f"/{project}/" if project else "/"
    lines = (tmp_path / ".git/info/exclude").read_text().splitlines()
    added = [l for l in lines if l and not l.startswith("#")]
    assert added == [f"{prefix}.vscode/", f"{prefix}.dbt/", f"{prefix}.lightdash/"]


def test_shipped_settings_split():
    required = json.loads((SETTINGS / "required_settings.json").read_text())
    defaults = json.loads((SETTINGS / "default_settings.json").read_text())
    assert not set(required) & set(defaults)
    assert required["dbt.profilesDirOverride"] == ".dbt"
    assert defaults["window.autoDetectColorScheme"] is True
    assert not (SETTINGS / "root_settings.json").exists()

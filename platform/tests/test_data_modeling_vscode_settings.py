import importlib.util
import json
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
    assert json.loads(merged)["url"] == "http://x//y"
    rc, user = run(tmp_path, merged)
    assert rc == 0 and user.read_text() == merged


def test_unreadable_settings_are_left_alone(tmp_path):
    rc, user = run(tmp_path, "{ not json")
    assert rc == 1
    assert user.read_text() == "{ not json"


def test_tasks_keep_users_own_tasks(tmp_path):
    platform = json.loads((SETTINGS / "tasks.json").read_text())
    label = platform["tasks"][0]["label"]
    user = tmp_path / "tasks.json"
    user.write_text(json.dumps({"version": "2.0.0", "tasks": [{"label": label, "command": "old"}, {"label": "mine", "command": "make"}]}))
    assert mvs.main(["x", "tasks", str(user), str(SETTINGS / "tasks.json")]) == 0
    tasks = json.loads(user.read_text())["tasks"]
    assert [t["label"] for t in tasks] == [label, "mine"]
    assert tasks[0] == platform["tasks"][0]


def test_shipped_settings_split():
    required = json.loads((SETTINGS / "required_settings.json").read_text())
    defaults = json.loads((SETTINGS / "default_settings.json").read_text())
    assert not set(required) & set(defaults)
    assert required["dbt.profilesDirOverride"] == ".dbt"
    assert defaults["window.autoDetectColorScheme"] is True
    assert not (SETTINGS / "root_settings.json").exists()

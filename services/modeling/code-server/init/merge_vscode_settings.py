"""Merge platform settings and tasks into the user's VS Code files without losing their changes.

settings: required ones are applied on every start, nested objects merged key by key;
defaults are added when the user has never had them; a changed platform default
replaces the old one only while the user still has the old value; a default
the user removed stays removed. The defaults applied last time are kept in
the state file to tell these cases apart.

Files are edited in place: only the top-level keys whose value changes are
rewritten or appended, so the user's comments and formatting elsewhere stay.

workspace: sets terminal.integrated.env.linux.GIT_BRANCH in a project's
.vscode/settings.json, created from the platform template when missing.

tasks: the platform's tasks replace the user's tasks with the same label,
tasks the platform shipped before but no longer ships are removed, and the
user's other tasks are kept. The labels shipped last time are kept in the
tasks state file.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

COLOR_THEME = "workbench.colorTheme"
AUTO_DETECT = "window.autoDetectColorScheme"
PREFERRED_DARK = "workbench.preferredDarkColorTheme"
PREFERRED_LIGHT = "workbench.preferredLightColorTheme"
TERMINAL_ENV = "terminal.integrated.env.linux"


def _scan(text: str, drop_comments: bool) -> str:
    """One pass outside strings: drop comments, or drop commas that close an object or array."""
    out: list[str] = []
    i, n = 0, len(text)
    in_string = False
    while i < n:
        c = text[i]
        if in_string:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_string = False
            i += 1
        elif c == '"':
            in_string = True
            out.append(c)
            i += 1
        elif drop_comments and text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif drop_comments and text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        elif not drop_comments and c == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if not (j < n and text[j] in "}]"):
                out.append(c)
            i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def strip_jsonc(text: str) -> str:
    """Remove comments and trailing commas, which VS Code allows in settings files."""
    return _scan(_scan(text, drop_comments=True), drop_comments=False)


def load_jsonc(path: str) -> dict | None:
    """The file's settings, {} when it is missing or empty, None when it can't be parsed."""
    return parse(read_text(path))


def deep_merge(base: dict, over: dict) -> dict:
    merged = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def merge(user: dict, required: dict, defaults: dict, applied: dict) -> dict:
    result = dict(user)
    for key, value in defaults.items():
        if key not in result:
            if key not in applied:
                result[key] = value
        elif key in applied and result[key] == applied[key]:
            result[key] = value
    if AUTO_DETECT not in applied and result.get(AUTO_DETECT) is True and COLOR_THEME in user:
        theme = user[COLOR_THEME]
        if isinstance(theme, str) and theme:
            slot = PREFERRED_LIGHT if "light" in theme.lower() else PREFERRED_DARK
            if slot not in user:
                result[slot] = theme
    return deep_merge(result, required)


def _skip_space(text: str, i: int) -> int:
    n = len(text)
    while i < n:
        if text[i] in " \t\r\n":
            i += 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            break
    return i


def _string_end(text: str, i: int) -> int:
    """Index after the string that starts at ``i``."""
    i += 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == '"':
            return i + 1
        i += 1
    raise ValueError("unterminated string")


def _value_end(text: str, i: int) -> int:
    """Index after the value that starts at ``i`` (trailing comments excluded)."""
    depth = 0
    last = i
    n = len(text)
    while i < n:
        nxt = _skip_space(text, i)
        if nxt != i:
            i = nxt
            continue
        c = text[i]
        if c == '"':
            i = _string_end(text, i)
            last = i
            continue
        if depth == 0 and c in ",}":
            return last
        if c in "{[":
            depth += 1
        elif c in "}]":
            depth -= 1
        i += 1
        last = i
    raise ValueError("unterminated value")


def top_level_spans(text: str) -> tuple[dict[str, tuple[int, int]], int, int | None]:
    """Value spans of the top-level keys, the index of the closing brace, and the end of the last value."""
    i = _skip_space(text, 0)
    if i >= len(text) or text[i] != "{":
        raise ValueError("not an object")
    i += 1
    spans: dict[str, tuple[int, int]] = {}
    last_end = None
    while True:
        i = _skip_space(text, i)
        if i < len(text) and text[i] == "}":
            return spans, i, last_end
        if i >= len(text) or text[i] != '"':
            raise ValueError("expected a key")
        key_end = _string_end(text, i)
        key = json.loads(text[i:key_end])
        i = _skip_space(text, key_end)
        if i >= len(text) or text[i] != ":":
            raise ValueError("expected ':'")
        start = _skip_space(text, i + 1)
        end = _value_end(text, start)
        spans[key] = (start, end)
        last_end = end
        i = _skip_space(text, end)
        if i < len(text) and text[i] == ",":
            i += 1


def _render(value) -> str:
    return json.dumps(value, indent=2).replace("\n", "\n  ")


def dump(data: dict) -> str:
    return json.dumps(data, indent=2) + "\n"


def patch_jsonc(text: str, old: dict, new: dict) -> str:
    """``text`` with the top-level keys that differ between ``old`` and ``new`` rewritten or appended."""
    if not text.strip() or set(old) - set(new):
        return dump(new)
    try:
        spans, close, last_end = top_level_spans(text)
    except ValueError:
        return dump(new)
    changed = [k for k in new if k not in old or old[k] != new[k]]
    replace = sorted(((spans[k], k) for k in changed if k in spans), reverse=True)
    append = [k for k in changed if k not in spans]
    out = text
    if append:
        body = ",".join(f'\n  {json.dumps(k)}: {_render(new[k])}' for k in append)
        if last_end is None:
            out = out[:close] + body + "\n" + out[close:]
        else:
            out = out[:last_end] + "," + body + out[last_end:]
    for (start, end), key in replace:
        out = out[:start] + _render(new[key]) + out[end:]
    try:
        if json.loads(strip_jsonc(out)) == new:
            return out
    except ValueError:
        pass
    return dump(new)


def write_text(path: str, text: str) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    prev = os.stat(path) if os.path.exists(path) else None
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".settings-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    if prev is not None:
        os.chmod(tmp, prev.st_mode & 0o777)
    owner = prev if prev is not None else os.stat(directory)
    if (owner.st_uid, owner.st_gid) != (os.getuid(), os.getgid()):
        try:
            os.chown(tmp, owner.st_uid, owner.st_gid)
        except PermissionError:
            pass
    os.replace(tmp, path)


def read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def parse(text: str) -> dict | None:
    if not text.strip():
        return {}
    try:
        data = json.loads(strip_jsonc(text))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def update_file(path: str, text: str, old: dict, new: dict) -> None:
    if new != old or not os.path.exists(path):
        write_text(path, patch_jsonc(text, old, new))


def task_labels(platform: dict) -> list[str]:
    return [t["label"] for t in platform.get("tasks", []) if isinstance(t, dict) and isinstance(t.get("label"), str)]


def merge_tasks(user: dict, platform: dict, shipped_before: list[str] | None = None) -> dict:
    ours = [t for t in platform.get("tasks", []) if isinstance(t, dict)]
    platform_labels = set(task_labels(platform)) | set(shipped_before or [])
    existing = user.get("tasks") if isinstance(user.get("tasks"), list) else []
    theirs = [t for t in existing if not (isinstance(t, dict) and t.get("label") in platform_labels)]
    return {**user, "version": platform.get("version", user.get("version")), "tasks": ours + theirs}


def unreadable(path: str) -> int:
    sys.stderr.write(f"Warning: {path} could not be read as JSON; left unchanged, platform settings not applied\n")
    return 1


def main(argv: list[str]) -> int:
    if len(argv) == 6 and argv[1] == "settings":
        user_path, required_path, defaults_path, state_path = argv[2:]
        with open(required_path, encoding="utf-8") as f:
            required = json.load(f)
        with open(defaults_path, encoding="utf-8") as f:
            defaults = json.load(f)
        text = read_text(user_path)
        user = parse(text)
        if user is None:
            return unreadable(user_path)
        update_file(user_path, text, user, merge(user, required, defaults, load_jsonc(state_path) or {}))
        write_text(state_path, dump(defaults))
        return 0
    if len(argv) == 5 and argv[1] == "tasks":
        user_path, platform_path, state_path = argv[2:]
        with open(platform_path, encoding="utf-8") as f:
            platform = json.load(f)
        text = read_text(user_path)
        user = parse(text)
        if user is None:
            return unreadable(user_path)
        state = load_jsonc(state_path) or {}
        shipped_before = state.get("labels") if isinstance(state.get("labels"), list) else []
        update_file(user_path, text, user, merge_tasks(user, platform, shipped_before))
        write_text(state_path, dump({"labels": task_labels(platform)}))
        return 0
    if len(argv) == 5 and argv[1] == "workspace":
        path, template_path, branch = argv[2:]
        if os.path.exists(path):
            text = read_text(path)
        elif os.path.exists(template_path):
            text = read_text(template_path)
        else:
            sys.stderr.write(f"Warning: {template_path} is missing; {path} not created\n")
            return 1
        current = parse(text)
        if current is None:
            return unreadable(path)
        env = current.get(TERMINAL_ENV) if isinstance(current.get(TERMINAL_ENV), dict) else {}
        updated = {**current, TERMINAL_ENV: {**env, "GIT_BRANCH": branch}}
        update_file(path, text, current if os.path.exists(path) else {}, updated)
        return 0
    sys.stderr.write(
        "usage: merge_vscode_settings.py settings USER REQUIRED DEFAULTS STATE\n"
        "       merge_vscode_settings.py tasks USER PLATFORM STATE\n"
        "       merge_vscode_settings.py workspace PROJECT_SETTINGS TEMPLATE GIT_BRANCH\n"
    )
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))

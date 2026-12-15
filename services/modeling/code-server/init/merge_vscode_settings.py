"""Merge platform settings and tasks into the user's VS Code files without losing their changes.

settings: required ones are applied on every start, nested objects merged key by key;
defaults are added when the user has never had them; a changed platform default
replaces the old one only while the user still has the old value; a default
the user removed stays removed. The defaults applied last time are kept in
the state file to tell these cases apart.

tasks: the platform's tasks replace the user's tasks with the same label;
the user's other tasks are kept.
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


def strip_jsonc(text: str) -> str:
    """Remove comments and trailing commas, which VS Code allows in settings files."""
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
            continue
        if c == '"':
            in_string = True
            out.append(c)
            i += 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        elif c == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                i += 1
            else:
                out.append(c)
                i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def load_jsonc(path: str) -> dict | None:
    """The file's settings, {} when it is missing or empty, None when it can't be parsed."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return {}
    if not text.strip():
        return {}
    try:
        data = json.loads(strip_jsonc(text))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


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


def write_json(path: str, data: dict) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".settings-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def merge_tasks(user: dict, platform: dict) -> dict:
    ours = [t for t in platform.get("tasks", []) if isinstance(t, dict)]
    labels = {t.get("label") for t in ours}
    theirs = [t for t in user.get("tasks", []) if not (isinstance(t, dict) and t.get("label") in labels)]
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
        user = load_jsonc(user_path)
        if user is None:
            return unreadable(user_path)
        merged = merge(user, required, defaults, load_jsonc(state_path) or {})
        if merged != user or not os.path.exists(user_path):
            write_json(user_path, merged)
        write_json(state_path, defaults)
        return 0
    if len(argv) == 4 and argv[1] == "tasks":
        user_path, platform_path = argv[2:]
        with open(platform_path, encoding="utf-8") as f:
            platform = json.load(f)
        user = load_jsonc(user_path)
        if user is None:
            return unreadable(user_path)
        merged = merge_tasks(user, platform)
        if merged != user or not os.path.exists(user_path):
            write_json(user_path, merged)
        return 0
    sys.stderr.write(
        "usage: merge_vscode_settings.py settings USER REQUIRED DEFAULTS STATE\n"
        "       merge_vscode_settings.py tasks USER PLATFORM\n"
    )
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))

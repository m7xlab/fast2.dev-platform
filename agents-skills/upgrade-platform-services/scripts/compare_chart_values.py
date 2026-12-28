#!/usr/bin/env python3
"""Compare a fast2.dev values template with two upstream chart versions.

Usage:
  compare_chart_values.py <template_values.yaml> <upstream-old.yaml> <upstream-new.yaml>

Upstream files come from `helm show values <chart> --repo <repo> --version <v>`.
Prints:
  REMOVED_USED   keys the template sets that the new chart no longer has
  TYPE_CHANGED   keys the template sets whose type changed in the new chart
  STALE          keys whose upstream default changed while the template still holds the old default
                 (the template pins the old value, so the chart bump alone does not apply it)
  OURS_DIFFER    keys whose upstream default changed and the template holds a value of its own
  NEW_TOP_LEVEL  top-level keys added by the new chart (inherited, usually nothing to do)
Templates the YAML parser cannot read (Jinja inside values) fall back to key paths only;
compare those by text: lines removed in the upstream diff that still appear in the template.
"""
import re
import sys

import yaml


def load_template(path):
    lines = []
    for line in open(path):
        if re.match(r"\s*\{%.*%\}\s*$", line):
            continue
        line = re.sub(r"\{\{.*?\}\}", "X", line)
        line = re.sub(r"\{%.*?%\}", "", line)
        lines.append(line)
    text = "".join(lines)
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError:
        keys, stack = set(), []
        for line in text.splitlines():
            m = re.match(r'^(\s*)([A-Za-z0-9_.\-"/]+):(\s|$)', line)
            if not m or line.strip().startswith("#"):
                continue
            indent = len(m.group(1))
            stack = [s for s in stack if s[0] < indent] + [(indent, m.group(2).strip('"'))]
            keys.add(".".join(s[1] for s in stack))
        return keys


def flat(obj, prefix=""):
    out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            out[key] = v
            if isinstance(v, dict):
                out.update(flat(v, key))
    return out


def main(template_path, old_path, new_path):
    old = flat(yaml.safe_load(open(old_path)) or {})
    new = flat(yaml.safe_load(open(new_path)) or {})
    tpl = load_template(template_path)
    parsed = isinstance(tpl, dict)
    tv = flat(tpl) if parsed else {k: None for k in tpl}

    removed = sorted(k for k in tv if k in old and k not in new)
    typed = sorted(
        k for k in tv if k in old and k in new and old[k] is not None and new[k] is not None
        and type(old[k]) is not type(new[k])
    )
    print(f"template keys: {len(tv)} ({'yaml' if parsed else 'key paths only'})")
    print("REMOVED_USED:", removed or "none")
    print("TYPE_CHANGED:", typed or "none")
    if parsed:
        for k in sorted(set(old) & set(new) & set(tv)):
            if isinstance(old[k], dict) or old[k] == new[k]:
                continue
            label = "STALE" if tv[k] == old[k] else "OURS_DIFFER"
            print(f"{label} {k}: template={tv[k]!r} old={old[k]!r} new={new[k]!r}")
    added = sorted(k for k in set(new) - set(old) if "." not in k)
    if added:
        print("NEW_TOP_LEVEL:", added)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])

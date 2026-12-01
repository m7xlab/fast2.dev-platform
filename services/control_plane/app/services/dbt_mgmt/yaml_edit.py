"""Comment-preserving YAML editing for dbt project config files.

Every existing write path used ``yaml.safe_dump`` (or the legacy UI's
``jsyaml.dump``), which destroys the heavy comment blocks in
``dbt_project.yml`` and friends. All config writes go through this
module instead: ``ruamel.yaml`` round-trip mode keeps comments, key
order and quoting intact for everything a patch does not touch.

Patch path format: a list of segments (str keys / int list indices),
e.g. ``["models", "carbid_faker_sales", "+meta", "owner"]``. A dotted
string is accepted as a convenience and split on ``.``.
"""
from __future__ import annotations

import re
from io import StringIO
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq


class PatchError(ValueError):
    """A patch path cannot be applied to the document."""


_KEY_RE = re.compile(r"^(?P<indent>\s*)(?:-\s+)?(?P<key>[A-Za-z0-9_.\-'\" ]+)\s*:(?:\s|$)")


def detect_style(raw: str) -> dict[str, tuple[int, int]]:
    """Sequence indent style of the source (files are authored by
    different emitters: ``clean-targets:`` lists sit at the key's column
    in ``dbt_project.yml`` but are indented by 2 in ``packages.yml`` /
    ``dbt-bouncer.yml`` / the DAG configs). Imitating the file's own
    style is what makes the round-trip byte-identical — a re-dump must
    never churn untouched lines."""
    parent_indent: int | None = None
    for line in raw.splitlines():
        m = _KEY_RE.match(line)
        if m and not line.lstrip().startswith("-"):
            parent_indent = len(m.group("indent"))
            continue
        stripped = line.lstrip()
        if stripped.startswith("- ") and parent_indent is not None:
            off = (len(line) - len(stripped)) - parent_indent
            if off <= 0:
                return {"mapping": 2, "sequence": 2, "offset": 0}
            return {"mapping": 2, "sequence": off + 2, "offset": off}
    return {}


def _yaml(indent_style: dict[str, tuple[int, int]] | None = None) -> YAML:
    y = YAML()  # round-trip mode (default)
    y.preserve_quotes = True
    # Long DAG_TAG / exclude_rules lines must not be re-wrapped.
    y.width = 4096
    if indent_style:
        y.indent(**indent_style)
    return y


def parse(raw: str) -> Any:
    """Round-trip parse (comments retained in the returned nodes)."""
    return _yaml().load(raw) or CommentedMap()


def dump(doc: Any, style_raw: str | None = None) -> str:
    """Serialise a round-trip document back to text (comments intact).

    ``style_raw`` is the original file text; when given, the emitter
    imitates its sequence-indent style and keeps a leading ``---``
    document-start marker."""
    buf = StringIO()
    _yaml(detect_style(style_raw) if style_raw else None).dump(doc, buf)
    out = buf.getvalue()
    if style_raw is not None:
        if style_raw.startswith("---") and not out.startswith("---"):
            out = "---\n" + out
        # Match the source's trailing-newline convention exactly.
        if out.endswith("\n") and not style_raw.endswith("\n"):
            out = out[:-1]
    return out


def roundtrip(raw: str) -> str:
    """Parse + dump with no changes — used to prove comment retention."""
    return dump(parse(raw), style_raw=raw)


def normalize_path(path: Any) -> list[Any]:
    """Accept ``["a", "b", 0]`` or ``"a.b.0"`` → list of segments."""
    if isinstance(path, str):
        return [seg for seg in path.split(".") if seg != ""]
    if isinstance(path, (list, tuple)):
        return list(path)
    raise PatchError(f"invalid patch path {path!r}: expected list or dotted string")


def get_path(doc: Any, path: Any, default: Any = None) -> Any:
    cur = doc
    for seg in normalize_path(path):
        try:
            if isinstance(cur, list):
                cur = cur[int(seg)]
            else:
                cur = cur[seg]
        except (KeyError, IndexError, ValueError, TypeError):
            return default
    return cur


def set_path(doc: Any, path: Any, value: Any) -> None:
    """Set ``value`` at ``path``, creating intermediate mappings."""
    segs = normalize_path(path)
    if not segs:
        raise PatchError("empty patch path")
    cur = doc
    for i, seg in enumerate(segs[:-1]):
        nxt = segs[i + 1]
        if isinstance(cur, list):
            try:
                idx = int(seg)
            except (TypeError, ValueError) as exc:
                raise PatchError(f"list index {seg!r} is not an integer") from exc
            if not 0 <= idx < len(cur):
                raise PatchError(f"list index {idx} out of range (len {len(cur)})")
            cur = cur[idx]
            continue
        if not isinstance(cur, dict):
            raise PatchError(f"cannot descend into {type(cur).__name__} at {segs[: i + 1]}")
        if seg not in cur or cur[seg] is None:
            cur[seg] = [] if isinstance(nxt, int) else CommentedMap()
        cur = cur[seg]

    last = segs[-1]
    if isinstance(cur, list):
        try:
            idx = int(last)
        except (TypeError, ValueError) as exc:
            raise PatchError(f"list index {last!r} is not an integer") from exc
        if not 0 <= idx < len(cur):
            raise PatchError(f"list index {idx} out of range (len {len(cur)})")
        cur[idx] = value
        return
    if not isinstance(cur, dict):
        raise PatchError(f"cannot set on {type(cur).__name__} at {segs}")
    cur[last] = value


def del_path(doc: Any, path: Any) -> None:
    """Remove the key/index at ``path`` (no-op when absent)."""
    segs = normalize_path(path)
    if not segs:
        return
    cur = doc
    for seg in segs[:-1]:
        try:
            cur = cur[int(seg)] if isinstance(cur, list) else cur[seg]
        except (KeyError, IndexError, ValueError, TypeError):
            return
    last = segs[-1]
    try:
        if isinstance(cur, list):
            del cur[int(last)]
        elif isinstance(cur, dict):
            cur.pop(last, None)
    except (KeyError, IndexError, ValueError, TypeError):
        return


def apply_patches(raw: str, patches: list[dict[str, Any]]) -> str:
    """Apply ``[{path, value}, ...]`` to ``raw`` preserving comments.

    ``value: null`` REMOVES the key (the API contract the parameter form
    uses for "delete parameter"). Returns the new file text. Raises
    :class:`PatchError` for paths that do not resolve (nothing is written
    when any patch fails).
    """
    doc = parse(raw)
    for patch in patches:
        if not isinstance(patch, dict) or "path" not in patch:
            raise PatchError(f"invalid patch {patch!r}: expected {{path, value}}")
        if patch.get("value") is None:
            del_path(doc, patch["path"])
        else:
            set_path(doc, patch["path"], patch["value"])
    return dump(doc, style_raw=raw)


def rename_root_key(raw: str, old: str, new: str) -> str:
    """Rename a top-level mapping key, preserving its comments/position.

    Used by the project rename flow to rewrite the ``profiles.yml``
    profile name (the root key) without reordering the document.
    """
    doc = parse(raw)
    if not isinstance(doc, dict) or old not in doc:
        return raw
    rebuilt: CommentedMap = CommentedMap()
    for key, value in doc.items():
        rebuilt[new if key == old else key] = value
    # Carry the comment maps over so per-entry comments survive.
    if hasattr(doc, "ca"):
        rebuilt.ca._items = {  # noqa: SLF001 — ruamel keeps comments here
            (new if k == old else k): v for k, v in doc.ca._items.items()  # noqa: SLF001
        }
        if doc.ca.comment is not None:
            rebuilt.ca.comment = doc.ca.comment
    return dump(rebuilt, style_raw=raw)

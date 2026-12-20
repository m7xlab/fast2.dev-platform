#!/usr/bin/env python3
"""Image versions for the fast2.dev monorepo.

services.yaml is the single source of truth. Release-please keeps the fast2.dev
part of each version in .release-please-manifest.json; images built on an
upstream product prefix it with `upstream` (v26.8.2-1.0.0).

Commands:
  sync      manifest -> services.yaml, pyproject.toml (f2dev) -> images.json -> every pinned image reference
            and every `package==version` pin of a Python package released from this repo
  check     exit 1 if anything is out of sync (used by CI and tests)
  changed   print the services whose files changed between two git refs, as JSON
  matrix    print build entries for the given slugs (or for released paths), as JSON
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SERVICES = ROOT / "services.yaml"
MANIFEST = ROOT / ".release-please-manifest.json"
IMAGES_JSON = ROOT / "platform" / "cli" / "config" / "images.json"
CONFIG_DIR = ROOT / "platform" / "cli" / "config"
PYPROJECT = ROOT / "pyproject.toml"

SCAN_ROOTS = [ROOT / "platform", ROOT / "services" / "control_plane" / "app"]
SCAN_SUFFIXES = {".yaml", ".yml", ".json", ".py", ".j2", ".md", ".yaml_template", ".tpl"}
SKIP_PARTS = {"__pycache__", ".venv", "node_modules", "tests", "data_lakehouse", "data_studio"}

# Python packages released from this repo and pinned elsewhere (pip `name==version`).
PACKAGE_PINS = {
    "fast2dev-dbt-runner": "services/dbt/workflow-runner",
}

# Config entries that carry a tag without the repository next to it.
CONFIG_TAG_KEYS = {
    ("data_services_config.json", "4.5_data_streaming", "image_tag"): "data-streaming",
    ("data_services_config.json", "5.0_data_orchestration", "image_tag"): "orchestration-airflow",
    ("infrastructure_services_config.json", "9.0_idp_sso_manager", "image_tag"): "console-idp",
    ("data_services_config.json", "13.0_data_mcp_hub", "airbyte_mcp_version"): "airbyte-mcp",
}


def load_services() -> dict:
    return yaml.safe_load(SERVICES.read_text())


def image_services(data: dict) -> list[dict]:
    return [s for s in data["services"] if s.get("image") and s.get("build", True)]


def expected_version(service: dict, manifest: dict) -> str:
    semver = manifest.get("." if service["slug"] == "platform" else service["path"])
    if semver is None:
        return service["version"]
    upstream = service.get("upstream")
    return f"v{upstream}-{semver}" if upstream else f"v{semver}"


def image_name(service: dict) -> str:
    return service["image"].rsplit("/", 1)[-1]


def iter_files():
    for base in SCAN_ROOTS:
        for p in base.rglob("*"):
            if p.is_file() and not (SKIP_PARTS & set(p.parts)) and (p.suffix in SCAN_SUFFIXES or p.name.endswith("_template")):
                yield p
    for p in (ROOT / "services").rglob("README.md"):
        if not (SKIP_PARTS & set(p.parts)):
            yield p


def rewrite_text(text: str, tags: dict[str, str]) -> str:
    lines = text.splitlines(keepends=True)
    for name, tag in tags.items():
        n = re.escape(name)
        lit = re.compile(rf"(m7xlab/{n}):(v[0-9A-Za-z.\-]+)(?![0-9A-Za-z.\-])")
        dflt = re.compile(rf'(m7xlab/{n}:\{{\{{[^}}]*default\(["\'])(v[^"\']+)(["\'])')
        pair = re.compile(rf'(m7xlab/{n}["\']\s*,\s*["\'])(v[^"\']+)(["\'])')
        repo = re.compile(rf"m7xlab/{n}[\"']?\s*,?\s*$")
        for i, line in enumerate(lines):
            line = lit.sub(lambda m: f"{m.group(1)}:{tag}", line)
            line = dflt.sub(lambda m: f"{m.group(1)}{tag}{m.group(3)}", line)
            line = pair.sub(lambda m: f"{m.group(1)}{tag}{m.group(3)}", line)
            lines[i] = line
            if repo.search(line.rstrip("\n")):
                for j in range(i + 1, min(i + 4, len(lines))):
                    m = re.match(r'(\s*"?(?:image_)?tag"?\s*:\s*)(["\']?)(v[0-9A-Za-z.\-]+)(["\']?)(,?\s*)$', lines[j].rstrip("\n"))
                    if m:
                        lines[j] = f"{m.group(1)}{m.group(2)}{tag}{m.group(4)}{m.group(5)}\n"
                        break
    return "".join(lines)


def package_pin_files():
    yield from iter_files()
    for path in PACKAGE_PINS.values():
        yield from (ROOT / path / "docs").rglob("*.md")


def rewrite_package_pins(manifest: dict, write: bool) -> list[str]:
    drift = []
    pins = {}
    for name, path in PACKAGE_PINS.items():
        if path in manifest:
            pins[name] = manifest[path]
        else:
            drift.append(f".release-please-manifest.json: no version for {path} ({name} pins cannot be checked)")
    for path in package_pin_files():
        text = path.read_bytes().decode("utf-8", errors="surrogateescape")
        new = text
        for name, version in pins.items():
            new = re.sub(
                rf"(?<![\w.-]){re.escape(name)}(\[[^\]]*\])?[ \t]*==[ \t]*v?[0-9](?:[0-9A-Za-z.+\-]*[0-9A-Za-z])?",
                lambda m, name=name, version=version: f"{name}{m.group(1) or ''}=={version}",
                new,
            )
        if new != text:
            drift.append(f"{path.relative_to(ROOT)}: Python package pin differs from .release-please-manifest.json")
            if write:
                path.write_bytes(new.encode("utf-8", errors="surrogateescape"))
    return drift


def rewrite_config_keys(tags_by_slug: dict[str, str], write: bool) -> list[str]:
    drift = []
    for (fname, section, key), slug in CONFIG_TAG_KEYS.items():
        path = CONFIG_DIR / fname
        text = path.read_text()
        pattern = re.compile(rf'("{re.escape(section)}"\s*:\s*\{{.*?"{key}"\s*:\s*")([^"]+)(")', re.S)
        m = pattern.search(text)
        if not m:
            drift.append(f"{fname}: {section}.{key} not found")
            continue
        if m.group(2) != tags_by_slug[slug]:
            drift.append(f"{fname}: {section}.{key} {m.group(2)} -> {tags_by_slug[slug]}")
            if write:
                path.write_text(text[: m.start(2)] + tags_by_slug[slug] + text[m.end(2):])
    return drift


def images_payload(data: dict) -> str:
    images = {
        s["slug"]: {"repository": s["image"], "tag": s["version"], "path": s["path"]}
        for s in image_services(data)
    }
    mirrors = data.get("registries", [])
    return json.dumps({"source": "services.yaml", "registries": mirrors, "images": images}, indent=2) + "\n"


def sync(write: bool) -> list[str]:
    drift: list[str] = []
    data = load_services()
    manifest = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}

    raw = SERVICES.read_text()
    for s in image_services(data):
        want = expected_version(s, manifest)
        if s["version"] != want:
            drift.append(f"services.yaml: {s['slug']} {s['version']} -> {want}")
            raw = re.sub(
                rf"(- slug: {re.escape(s['slug'])}\n(?:\s{{4}}.*\n)*?\s{{4}}version: ){re.escape(s['version'])}\n",
                rf"\g<1>{want}\n",
                raw,
            )
            s["version"] = want
    if write:
        SERVICES.write_text(raw)

    payload = images_payload(data)
    if not IMAGES_JSON.exists() or IMAGES_JSON.read_text() != payload:
        drift.append(f"{IMAGES_JSON.relative_to(ROOT)} out of date")
        if write:
            IMAGES_JSON.write_text(payload)

    tags = {image_name(s): s["version"] for s in image_services(data)}
    for path in iter_files():
        if path == IMAGES_JSON:
            continue
        text = path.read_text(errors="ignore")
        if "m7xlab/fast2dev-" not in text:
            continue
        new = rewrite_text(text, tags)
        if new != text:
            drift.append(f"{path.relative_to(ROOT)}: pinned image tag differs from services.yaml")
            if write:
                path.write_text(new)

    platform_semver = manifest.get(".")
    if platform_semver and PYPROJECT.exists():
        text = PYPROJECT.read_text()
        new = re.sub(r'(?m)^(version = ")[^"]+(")', rf"\g<1>{platform_semver}\g<2>", text, count=1)
        if new != text:
            drift.append(f"pyproject.toml: version -> {platform_semver}")
            if write:
                PYPROJECT.write_text(new)

    drift += rewrite_config_keys({s["slug"]: s["version"] for s in image_services(data)}, write)
    drift += rewrite_package_pins(manifest, write)
    return drift


def changed(base: str, head: str) -> list[dict]:
    out = subprocess.run(["git", "diff", "--name-only", f"{base}...{head}"], capture_output=True, text=True, check=True, cwd=ROOT).stdout
    files = [f for f in out.splitlines() if f]
    data = load_services()
    hits = []
    for s in image_services(data):
        prefix = s["path"].rstrip("/") + "/"
        if any(f.startswith(prefix) for f in files):
            if s["slug"] == "platform":
                continue
            hits.append(s["slug"])
    platform_paths = ("platform/", "terraform-modules/", "services.yaml")
    if any(f.startswith(platform_paths) for f in files):
        hits.append("platform")
    return matrix(sorted(set(hits)))


def matrix(slugs: list[str]) -> list[dict]:
    data = load_services()
    by_slug = {s["slug"]: s for s in image_services(data)}
    rows = []
    for slug in slugs:
        s = by_slug.get(slug)
        if not s:
            continue
        context = s.get("context", s["path"])
        dockerfile = f"{s['path']}/{s.get('dockerfile', 'Dockerfile')}"
        rows.append({
            "slug": slug,
            "path": s["path"],
            "context": context,
            "dockerfile": dockerfile,
            "image": image_name(s),
            "version": s["version"],
            "platforms": s.get("platforms", "linux/amd64,linux/arm64"),
        })
    return rows


def released_slugs(paths_released: list[str]) -> list[str]:
    data = load_services()
    by_path = {s["path"]: s["slug"] for s in image_services(data)}
    return [("platform" if p == "." else by_path[p]) for p in paths_released if p == "." or p in by_path]


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sync")
    sub.add_parser("check")
    c = sub.add_parser("changed")
    c.add_argument("base")
    c.add_argument("head")
    m = sub.add_parser("matrix")
    m.add_argument("--slugs", default="")
    m.add_argument("--released-paths", default="")
    args = ap.parse_args()

    if args.cmd in ("sync", "check"):
        drift = sync(write=args.cmd == "sync")
        for d in drift:
            print(d)
        if args.cmd == "check" and drift:
            print("\nRun: python scripts/versions.py sync", file=sys.stderr)
            return 1
        return 0
    if args.cmd == "changed":
        print(json.dumps(changed(args.base, args.head)))
        return 0
    if args.cmd == "matrix":
        if args.released_paths:
            slugs = released_slugs(json.loads(args.released_paths))
        else:
            slugs = [s for s in args.slugs.split(",") if s]
        print(json.dumps(matrix(slugs)))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())

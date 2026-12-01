"""Stop older pipeline runs of the same branch so only the newest commit is checked."""
from __future__ import annotations

import json

from .util import CIError, bullet, info, ok, run, section, warn

ACTIVE = ("Pending", "Running", "")


def older_runs(items: list[dict], self_name: str) -> list[str]:
    """Names of active workflows created before ``self_name`` (same label set)."""
    me = next((i for i in items if i["metadata"]["name"] == self_name), None)
    if me is None:
        raise CIError(f"workflow {self_name} not found in the listing")
    created = me["metadata"]["creationTimestamp"]
    out = []
    for item in items:
        meta = item["metadata"]
        if meta["name"] == self_name:
            continue
        if (item.get("status") or {}).get("phase", "") not in ACTIVE:
            continue
        if (item.get("spec") or {}).get("shutdown"):
            continue
        if meta["creationTimestamp"] < created:
            out.append(meta["name"])
    return sorted(out)


def supersede(namespace: str, self_name: str, pipeline: str, project: str, branch_label: str) -> list[str]:
    section("Supersede older runs of this branch")
    if not (project and branch_label):
        warn("project or branch label is empty — nothing to compare, skipping")
        return []
    selector = f"pipeline={pipeline},project={project},git-branch={branch_label}"
    info(f"selector  {selector}")
    proc = run(
        ["kubectl", "get", "workflows.argoproj.io", "-n", namespace, "-l", selector, "-o", "json"],
        capture=True,
        quiet=True,
        separate_stderr=True,
        label="list workflows of this branch",
    )
    items = (json.loads(proc.stdout or "{}") or {}).get("items") or []
    names = older_runs(items, self_name)
    if not names:
        ok("no older run of this branch is active")
        return []
    for name in names:
        bullet(f"stopping {name}")
        run(
            ["kubectl", "patch", "workflows.argoproj.io", name, "-n", namespace,
             "--type", "merge", "-p", '{"spec":{"shutdown":"Stop"}}'],
            check=False,
            quiet=True,
            label=f"stop {name}",
        )
    ok(f"stopped {len(names)} older run(s); this run continues with the newest commit")
    return names

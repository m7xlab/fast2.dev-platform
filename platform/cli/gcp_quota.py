"""CPU quota check for new GCP projects.

New projects may use only 12 CPUs, which is not enough for the platform. Phase 1 asks Google
for more (terraform unit 02-1-cpu-quota); this check stops at the end of Phase 1 when the granted
limit is still too low, instead of letting services fail with "GCE quota exceeded" later.
"""
from __future__ import annotations

import json
import subprocess

MIN_PLATFORM_CPUS = 24


def cpu_limits(project_desc: dict, region_desc: dict) -> dict:
    def limit(desc, metric):
        for q in desc.get("quotas", []):
            if q.get("metric") == metric:
                return int(q.get("limit", 0))
        return None

    return {
        "all_regions": limit(project_desc, "CPUS_ALL_REGIONS"),
        "region": limit(region_desc, "CPUS"),
    }


def cpu_quota_shortfall(limits: dict, required: int = MIN_PLATFORM_CPUS) -> dict:
    return {name: value for name, value in limits.items() if value is not None and value < required}


def read_cpu_limits(project: str, region: str) -> dict:
    def describe(*args):
        out = subprocess.run(["gcloud", "compute", *args, "--project", project, "--format=json"],
                             capture_output=True, text=True, check=True).stdout
        return json.loads(out)

    return cpu_limits(describe("project-info", "describe"), describe("regions", "describe", region))


def quota_message(project: str, shortfall: dict, required: int = MIN_PLATFORM_CPUS) -> str:
    names = {"all_regions": "CPUs (all regions)", "region": "CPUs (region)"}
    lines = [f"❌ CPU quota too low for project {project}: the platform needs at least {required} CPUs."]
    lines += [f"   {names[k]}: {v}" for k, v in shortfall.items()]
    lines += [
        "   Phase 1 already asked Google for more. Approve or check the request at",
        f"   https://console.cloud.google.com/iam-admin/quotas?project={project}",
        "   then run `f2dev install` again to continue.",
    ]
    return "\n".join(lines)

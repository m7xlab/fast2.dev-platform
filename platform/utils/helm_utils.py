"""Helm + kubectl helpers shared across deployer services."""
from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)


GENERATE_ONLY_ENV = "FAST2DEV_GENERATE_ONLY"


def generate_only() -> bool:
    """True while the installer runs with --generate-only (no cluster behind the kubeconfig)."""
    return os.environ.get(GENERATE_ONLY_ENV) == "1"


def add_or_keep_helm_repo(chart_repo_name: str, chart_repo: str, dry_run: bool = False) -> None:
    """Helm repo add that tolerates exit 1 when the name is already registered."""
    cmd = ["helm", "repo", "add", chart_repo_name, chart_repo]
    cmd_str = " ".join(cmd)
    if dry_run or generate_only():
        logger.info("[DRY-RUN] Would execute: %s", cmd_str)
        print(f"[DRY-RUN] Would execute: {cmd_str}")
        return
    logger.debug("Executing command: %s", cmd_str)
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode == 0:
        logger.debug("Command output: %s", result.stdout)
        return
    combined = (result.stderr or result.stdout or "").strip()
    if "already exists" in combined.lower():
        logger.info("Helm repo '%s' already exists; reusing it", chart_repo_name)
        return
    logger.error("Command failed: %s", cmd_str)
    logger.error("Status code: %s", result.returncode)
    logger.error("Output: %s", result.stdout)
    logger.error("Error: %s", result.stderr)
    raise RuntimeError(f"Execution failed for command {cmd_str}: {combined}")


# Pods may need new nodes from the cluster autoscaler (GKE node pool
# scale-up + image pulls), which can take well over 5 minutes. Every
# pod-readiness wait uses at least this timeout.
MIN_POD_READY_TIMEOUT_S = 1800
# Pod objects are created within seconds of a deploy (even if they stay
# Pending waiting for a node). If none match the selector after this long,
# the selector is wrong -- fail fast instead of waiting the full timeout.
NO_PODS_GRACE_S = 300


STALE_EVICTION_MARGIN_S = 120


def _ready_condition(pod: dict) -> dict:
    return next((c for c in pod.get("status", {}).get("conditions", []) if c.get("type") == "Ready"), {})


def _is_evicted(pod: dict) -> bool:
    status = pod.get("status", {})
    return status.get("phase") == "Failed" and status.get("reason") == "Evicted"


def _pod_owner(pod: dict) -> str:
    owners = pod["metadata"].get("ownerReferences") or [{}]
    return owners[0].get("uid") or pod["metadata"]["name"]


def _timestamp(value) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _eviction_time(pod: dict) -> datetime | None:
    """When the pod was evicted: DisruptionTarget condition, else container end, else Ready change."""
    status = pod.get("status", {})
    conditions = {c.get("type"): c for c in status.get("conditions", [])}
    stamp = _timestamp(conditions.get("DisruptionTarget", {}).get("lastTransitionTime"))
    if stamp:
        return stamp
    finished = [_timestamp((c.get("state", {}).get("terminated") or {}).get("finishedAt"))
                for c in status.get("containerStatuses", [])]
    finished = [f for f in finished if f]
    if finished:
        return max(finished)
    return _timestamp(conditions.get("Ready", {}).get("lastTransitionTime"))


def _evicted_before(pod: dict, moment: datetime) -> bool:
    """Evicted well before the wait started: left over from before this upgrade.

    The margin covers a difference between the local clock and the cluster clock.
    """
    evicted = _eviction_time(pod)
    return bool(evicted and evicted < moment - timedelta(seconds=STALE_EVICTION_MARGIN_S))


def _replaced(pod: dict, pods: list[dict]) -> bool:
    """A pod of the same owner, created after the eviction, has not failed.

    Without an eviction time, the evicted pod's own creation time is the baseline.
    """
    evicted = _eviction_time(pod) or _timestamp(pod["metadata"].get("creationTimestamp"))
    if not evicted:
        return False
    for other in pods:
        created = _timestamp(other["metadata"].get("creationTimestamp"))
        if (other is not pod and _pod_owner(other) == _pod_owner(pod) and not _is_evicted(other)
                and other.get("status", {}).get("phase") != "Failed" and created and created >= evicted):
            return True
    return False


def wait_for_pods_ready(
    label_selector: str,
    namespace: str,
    kubeconfig: str,
    timeout_seconds: int = 300,
    poll_interval: int = 5,
) -> None:
    """Poll kubectl get pods until matching pods are Ready; replaces kubectl wait.

    ``timeout_seconds`` is raised to at least ``MIN_POD_READY_TIMEOUT_S``.
    """
    if generate_only():
        logger.info("[GENERATE-ONLY] Not waiting for pods %s in %s", label_selector, namespace)
        return
    timeout_seconds = max(timeout_seconds, MIN_POD_READY_TIMEOUT_S)
    start = time.monotonic()
    wait_started = datetime.now(timezone.utc)
    deadline = start + timeout_seconds
    last_status = ""
    seen_pods = False
    while time.monotonic() < deadline:
        cmd = [
            "kubectl", "get", "pods",
            "-n", namespace,
            "-l", label_selector,
            "-o", "json",
            "--kubeconfig", kubeconfig,
        ]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        except subprocess.TimeoutExpired:
            logger.warning("kubectl get pods timed out; retrying")
            time.sleep(poll_interval)
            continue
        if result.returncode != 0:
            logger.warning("kubectl get pods failed: %s", (result.stderr or "").strip())
            time.sleep(poll_interval)
            continue
        try:
            pods = json.loads(result.stdout or "{}").get("items", [])
        except ValueError:
            logger.warning("kubectl get pods returned invalid JSON; retrying")
            time.sleep(poll_interval)
            continue
        if not pods:
            last_status = "no matching pods yet"
            if not seen_pods and time.monotonic() - start > NO_PODS_GRACE_S:
                raise TimeoutError(
                    f"No pods match {label_selector!r} in {namespace!r} after "
                    f"{NO_PODS_GRACE_S}s -- check the label selector / that the "
                    f"workload was deployed."
                )
            time.sleep(poll_interval)
            continue
        seen_pods = True
        all_ready = True
        active = 0
        summary = []
        for pod in pods:
            pod_name = pod["metadata"]["name"]
            phase = pod.get("status", {}).get("phase", "Unknown")
            if _is_evicted(pod) and (_evicted_before(pod, wait_started) or _replaced(pod, pods)):
                summary.append(f"{pod_name}=Evicted/ignored")
                continue
            active += 1
            ready = _ready_condition(pod).get("status") == "True"
            summary.append(f"{pod_name}={phase}/{'ready' if ready else 'not-ready'}")
            if phase not in ("Running", "Succeeded") or not ready:
                all_ready = False
        last_status = "; ".join(summary)
        if all_ready and active:
            logger.info("All pods ready: %s", last_status)
            return
        logger.info("Waiting: %s", last_status)
        time.sleep(poll_interval)
    raise TimeoutError(
        f"Pods matching {label_selector!r} in {namespace!r} not Ready after "
        f"{timeout_seconds}s. Last status: {last_status}"
    )


def pods_exist(label_selector: str, namespace: str, kubeconfig: str) -> bool:
    """True if at least one pod matches ``label_selector`` in ``namespace``."""
    if generate_only():
        return False
    try:
        result = subprocess.run(
            ["kubectl", "get", "pods", "-n", namespace, "-l", label_selector,
             "-o", "name", "--kubeconfig", kubeconfig],
            capture_output=True, text=True, timeout=15,
        )
    except subprocess.TimeoutExpired:
        return False
    return result.returncode == 0 and bool(result.stdout.strip())


def wait_for_endpoints_ready(
    service_name: str,
    namespace: str,
    kubeconfig: str,
    timeout_seconds: int = 180,
    poll_interval: int = 5,
) -> None:
    """Poll until a Service has at least one READY backend address.

    A pod reporting ``Ready`` does not guarantee its Service endpoint is serving yet
    (endpoint registration and, for admission webhooks, the serving cert can lag). Callers
    that immediately create an object guarded by that Service's webhook (e.g. a
    RunnerDeployment behind the actions-runner-controller admission webhook) otherwise race
    it and fail with ``connect: connection refused``. This waits for the endpoint to carry a
    ready address before returning. Best-effort: on timeout it logs and returns rather than
    raising, so a slow endpoint degrades to the old behaviour instead of failing the phase.
    """
    if generate_only():
        logger.info("[GENERATE-ONLY] Not waiting for endpoints of %s in %s", service_name, namespace)
        return
    deadline = time.monotonic() + timeout_seconds
    last = ""
    while time.monotonic() < deadline:
        try:
            result = subprocess.run(
                ["kubectl", "get", "endpoints", service_name, "-n", namespace,
                 "-o", "jsonpath={range .subsets[*]}{.addresses[*].ip}{\" \"}{end}",
                 "--kubeconfig", kubeconfig],
                capture_output=True, text=True, timeout=15,
            )
        except subprocess.TimeoutExpired:
            time.sleep(poll_interval); continue
        if result.returncode == 0 and result.stdout.strip():
            logger.info("Endpoints ready for %s: %s", service_name, result.stdout.strip())
            return
        last = (result.stderr or "no ready addresses").strip()
        logger.info("Waiting for endpoints of %s in %s (%s)", service_name, namespace, last)
        time.sleep(poll_interval)
    logger.warning(
        "Endpoints for %s in %s not ready after %ss (%s); proceeding anyway",
        service_name, namespace, timeout_seconds, last,
    )


def delete_finished_jobs(names, namespace: str, kubeconfig: str | None) -> list[str]:
    """Delete finished Jobs so ``helm upgrade`` can recreate them.

    A Job's pod template is immutable: any change to it (a new image, for example) makes the
    upgrade fail with "field is immutable" while the old Job still exists. Running Jobs are left
    alone. Returns the deleted names.
    """
    if generate_only():
        return []
    base = ["kubectl", "--kubeconfig", kubeconfig] if kubeconfig else ["kubectl"]
    deleted = []
    for name in names:
        result = subprocess.run(
            [*base, "get", "job", name, "-n", namespace, "--ignore-not-found",
             "-o", "jsonpath={.status.succeeded}/{.status.failed}/{.status.active}"],
            capture_output=True, text=True,
        )
        status = (result.stdout or "").strip()
        if result.returncode != 0 or not status:
            continue
        succeeded, failed, active = (status.split("/") + ["", "", ""])[:3]
        if active not in ("", "0"):
            continue
        if succeeded not in ("", "0") or failed not in ("", "0"):
            subprocess.run([*base, "delete", "job", name, "-n", namespace, "--ignore-not-found", "--wait=true"],
                           capture_output=True, text=True)
            deleted.append(name)
    return deleted

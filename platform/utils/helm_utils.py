"""Helm + kubectl helpers shared across deployer services."""
from __future__ import annotations

import logging
import os
import subprocess
import time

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
    deadline = start + timeout_seconds
    last_status = ""
    seen_pods = False
    while time.monotonic() < deadline:
        cmd = [
            "kubectl", "get", "pods",
            "-n", namespace,
            "-l", label_selector,
            "-o", "jsonpath={range .items[*]}{.metadata.name}={.status.conditions[?(@.type==\"Ready\")].status} {.status.phase} {.status.reason}{\"\\n\"}{end}",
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
        lines = [ln.strip() for ln in result.stdout.splitlines() if ln.strip()]
        if not lines:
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
        for line in lines:
            parts = line.split()
            if len(parts) not in (2, 3):
                all_ready = False
                summary.append(line)
                continue
            name_status, phase = parts[:2]
            reason = parts[2] if len(parts) == 3 else ""
            pod_name = name_status.rsplit("=", 1)[0]
            if phase == "Failed" and reason == "Evicted":
                summary.append(f"{pod_name}=Evicted/ignored")
                continue
            active += 1
            ready_flag = "ready" if name_status.endswith("=True") else "not-ready"
            summary.append(f"{pod_name}={phase}/{ready_flag}")
            if phase not in ("Running", "Succeeded") or not name_status.endswith("=True"):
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

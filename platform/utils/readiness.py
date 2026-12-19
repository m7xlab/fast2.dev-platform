"""Readiness checks the installer runs before it marks a service as deployed.

Two kinds of checks:

* gates   -- things the next services need (Vault mount, DB users, CRDs, webhooks, issuers).
             They are polled with a short timeout and raise ``GateError`` with the reason.
             States that do not recover by waiting (CrashLoopBackOff after several restarts,
             image pull errors, failed Jobs, ExternalSecrets that keep failing) raise early.
* eventual -- things that converge on their own and are only reported (certificates, DNS).
             See ``cli/health_report.py``.
"""
from __future__ import annotations

import json
import subprocess
import time
from typing import Callable

from utils.helm_utils import generate_only

KUBECTL_TIMEOUT_S = 30
POLL_S = 5

# How long a bad state may persist before it is treated as final.
CRASHLOOP_RESTARTS = 4
IMAGE_PULL_GRACE_S = 300
CONFIG_ERROR_GRACE_S = 180
EXTERNAL_SECRET_GRACE_S = 180

BAD_WAIT_REASONS_IMAGE = {"ImagePullBackOff", "ErrImagePull", "InvalidImageName"}
BAD_WAIT_REASONS_CONFIG = {"CreateContainerConfigError", "CreateContainerError"}


class GateError(Exception):
    """A readiness gate failed; the message names what is wrong."""


# --------------------------------------------------------------------------- kubectl


def kubectl(args: list[str], kubeconfig: str | None, timeout: int = KUBECTL_TIMEOUT_S,
            stdin: str | None = None) -> subprocess.CompletedProcess:
    base = ["kubectl", "--kubeconfig", kubeconfig] if kubeconfig else ["kubectl"]
    try:
        return subprocess.run([*base, *args], capture_output=True, text=True, timeout=timeout, input=stdin)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", "kubectl timed out")


def get_json(args: list[str], kubeconfig: str | None) -> dict | None:
    """``kubectl get ... -o json``; None when the call fails (missing CRD, API hiccup)."""
    res = kubectl([*args, "-o", "json"], kubeconfig)
    if res.returncode != 0:
        return None
    try:
        return json.loads(res.stdout)
    except ValueError:
        return None


def items(args: list[str], kubeconfig: str | None) -> list[dict]:
    data = get_json(args, kubeconfig)
    return (data or {}).get("items", [])


def condition(obj: dict, ctype: str) -> dict | None:
    for cond in (obj.get("status") or {}).get("conditions") or []:
        if cond.get("type") == ctype:
            return cond
    return None


def api_proxy_get(namespace: str, service: str, port: str | int, path: str,
                  kubeconfig: str | None) -> tuple[bool, str]:
    """GET a cluster Service through the API server proxy (no tools needed in the pod)."""
    raw = f"/api/v1/namespaces/{namespace}/services/{service}:{port}/proxy/{path.lstrip('/')}"
    res = kubectl(["get", "--raw", raw], kubeconfig)
    return res.returncode == 0, (res.stdout if res.returncode == 0 else res.stderr).strip()


ERROR_MARKERS = ("ERROR", "FATAL", "Error:", "error:", "Exception:", "Traceback", "panic:", "fatal:")


def log_tail(namespace: str, pod: str, container: str | None, kubeconfig: str | None,
             previous: bool = False, lines: int = 80) -> str:
    """The error lines of the last ``lines`` log lines, or the last 10 lines when none match."""
    args = ["logs", pod, "-n", namespace, f"--tail={lines}"]
    if container:
        args += ["-c", container]
    if previous:
        args.append("--previous")
    res = kubectl(args, kubeconfig)
    text = (res.stdout or res.stderr).strip()
    all_lines = text.splitlines()
    errors = [ln for ln in all_lines if any(m in ln for m in ERROR_MARKERS) and not ln.lstrip().startswith("at ")]
    return "\n".join((errors or all_lines)[-10:])


# --------------------------------------------------------------------------- polling


def wait_until(check: Callable[[], tuple[bool, str]], timeout_s: int, what: str,
               log: Callable[[str], None] = print) -> str:
    """Poll ``check`` until it reports done. ``check`` may raise GateError to stop early."""
    if generate_only():
        return "skipped (generate-only)"
    deadline = time.monotonic() + timeout_s
    last = ""
    announced = 0.0
    while True:
        done, detail = check()
        if done:
            return detail
        if detail != last or time.monotonic() - announced > 60:
            log(f"      ⏳ {what}: {detail}")
            announced = time.monotonic()
        last = detail
        if time.monotonic() >= deadline:
            raise GateError(f"{what} not ready after {timeout_s}s: {detail}")
        time.sleep(POLL_S)


# --------------------------------------------------------------------------- namespace checks


def _workload_status(namespace: str, kubeconfig: str | None) -> list[str]:
    """Names of Deployments/StatefulSets/DaemonSets that are not fully ready."""
    pending = []
    for kind in ("deployments", "statefulsets"):
        for obj in items(["get", kind, "-n", namespace], kubeconfig):
            want = (obj.get("spec") or {}).get("replicas", 1)
            st = obj.get("status") or {}
            ready = st.get("readyReplicas", 0) or 0
            if want and ready < want:
                pending.append(f"{kind[:-1]}/{obj['metadata']['name']} {ready}/{want}")
    for obj in items(["get", "daemonsets", "-n", namespace], kubeconfig):
        st = obj.get("status") or {}
        want, ready = st.get("desiredNumberScheduled", 0), st.get("numberReady", 0)
        if ready < want:
            pending.append(f"daemonset/{obj['metadata']['name']} {ready}/{want}")
    return pending


def _pod_failures(namespace: str, kubeconfig: str | None, now: float) -> list[str]:
    """Pods in a state that waiting will not fix, with their reason and log tail."""
    failures = []
    for pod in items(["get", "pods", "-n", namespace], kubeconfig):
        name = pod["metadata"]["name"]
        owners = [o.get("kind") for o in pod["metadata"].get("ownerReferences") or []]
        if "Job" in owners:
            continue  # judged through the Job
        statuses = (pod.get("status") or {}).get("containerStatuses") or []
        statuses += (pod.get("status") or {}).get("initContainerStatuses") or []
        for cs in statuses:
            waiting = (cs.get("state") or {}).get("waiting") or {}
            reason = waiting.get("reason", "")
            restarts = cs.get("restartCount", 0)
            started = pod["metadata"].get("creationTimestamp", "")
            age = now - _ts(started) if started else 0
            if reason == "CrashLoopBackOff" and restarts >= CRASHLOOP_RESTARTS:
                tail = log_tail(namespace, name, cs["name"], kubeconfig, previous=True)
                failures.append(f"pod {name} container {cs['name']} CrashLoopBackOff "
                                f"({restarts} restarts). Last log lines:\n{_indent(tail)}")
            elif reason in BAD_WAIT_REASONS_IMAGE and age > IMAGE_PULL_GRACE_S:
                failures.append(f"pod {name} container {cs['name']} {reason}: {waiting.get('message', '')}")
            elif reason in BAD_WAIT_REASONS_CONFIG and age > CONFIG_ERROR_GRACE_S:
                failures.append(f"pod {name} container {cs['name']} {reason}: {waiting.get('message', '')}")
    return failures


def _job_failures(namespace: str, kubeconfig: str | None, since: float | None = None) -> list[str]:
    """Failed Jobs of this run. CronJob runs and Jobs created before ``since`` are ignored."""
    failures = []
    for job in items(["get", "jobs", "-n", namespace], kubeconfig):
        owners = [o.get("kind") for o in job["metadata"].get("ownerReferences") or []]
        if "CronJob" in owners:
            continue
        if since and _ts(job["metadata"].get("creationTimestamp", "")) < since - 60:
            continue
        cond = condition(job, "Failed")
        if cond and cond.get("status") == "True":
            name = job["metadata"]["name"]
            pods = items(["get", "pods", "-n", namespace, "-l", f"job-name={name}"], kubeconfig)
            tail = log_tail(namespace, pods[-1]["metadata"]["name"], None, kubeconfig) if pods else ""
            failures.append(f"job {name} failed ({cond.get('reason', '')}: {cond.get('message', '')})."
                            + (f" Last log lines:\n{_indent(tail)}" if tail else ""))
    return failures


def _external_secret_status(namespace: str, kubeconfig: str | None, now: float) -> tuple[list[str], list[str]]:
    """(not yet synced, failing past the grace period)."""
    waiting, failing = [], []
    for es in items(["get", "externalsecrets.external-secrets.io", "-n", namespace], kubeconfig):
        name = es["metadata"]["name"]
        cond = condition(es, "Ready")
        if cond and cond.get("status") == "True":
            continue
        msg = (cond or {}).get("message", "not synced yet")
        since = _ts((cond or {}).get("lastTransitionTime") or es["metadata"].get("creationTimestamp", ""))
        if cond and cond.get("reason") == "SecretSyncedError" and now - since > EXTERNAL_SECRET_GRACE_S:
            failing.append(f"externalsecret {name}: {msg}")
        else:
            waiting.append(f"externalsecret {name}")
    return waiting, failing


def wait_namespace_converged(namespace: str, kubeconfig: str | None, timeout_s: int = 1200,
                             log: Callable[[str], None] = print, since: float | None = None) -> None:
    """Every workload ready, every ExternalSecret synced, no failed Jobs or broken pods.

    Pending pods (waiting for the cluster autoscaler) count as waiting, not failing; the
    timeout is long enough for a node pool scale-up.
    """
    def check() -> tuple[bool, str]:
        now = time.time()
        failures = _pod_failures(namespace, kubeconfig, now) + _job_failures(namespace, kubeconfig, since)
        es_waiting, es_failing = _external_secret_status(namespace, kubeconfig, now)
        failures += es_failing
        if failures:
            raise GateError(f"namespace {namespace}:\n  - " + "\n  - ".join(failures))
        pending = _workload_status(namespace, kubeconfig) + es_waiting
        return (not pending), ", ".join(pending) or "ready"

    wait_until(check, timeout_s, f"namespace {namespace}", log)


# --------------------------------------------------------------------------- specific gates


def wait_job_complete(namespace: str, job: str, kubeconfig: str | None, timeout_s: int = 600,
                      log: Callable[[str], None] = print) -> None:
    def check() -> tuple[bool, str]:
        obj = get_json(["get", "job", job, "-n", namespace], kubeconfig)
        if obj is None:
            return False, "not created yet"
        if (condition(obj, "Complete") or {}).get("status") == "True":
            return True, "complete"
        failures = [f for f in _job_failures(namespace, kubeconfig) if f.startswith(f"job {job} ")]
        if failures:
            raise GateError(failures[0])
        return False, "running"

    wait_until(check, timeout_s, f"job {namespace}/{job}", log)


def wait_condition(resource: str, kubeconfig: str | None, ctype: str = "Ready",
                   namespace: str | None = None, timeout_s: int = 300,
                   log: Callable[[str], None] = print) -> None:
    """``resource`` like ``clusterissuer/letsencrypt`` or ``clustersecretstore/vault-backend``."""
    args = ["get", resource] + (["-n", namespace] if namespace else [])

    def check() -> tuple[bool, str]:
        obj = get_json(args, kubeconfig)
        if obj is None:
            return False, "not found yet"
        cond = condition(obj, ctype)
        if cond and cond.get("status") == "True":
            return True, ctype
        return False, (cond or {}).get("message") or f"{ctype} not reported yet"

    wait_until(check, timeout_s, resource, log)


def wait_all_ready(kind: str, kubeconfig: str | None, namespace: str | None = None,
                   timeout_s: int = 300, log: Callable[[str], None] = print) -> None:
    """Every object of ``kind`` (cluster-wide when namespace is None) reports Ready=True."""
    args = ["get", kind] + (["-n", namespace] if namespace else [])

    def check() -> tuple[bool, str]:
        objs = items(args, kubeconfig)
        if not objs:
            return False, f"no {kind} yet"
        bad = [f"{o['metadata']['name']}: {(condition(o, 'Ready') or {}).get('message', 'not ready')}"
               for o in objs if (condition(o, "Ready") or {}).get("status") != "True"]
        return (not bad), "; ".join(bad) or "ready"

    wait_until(check, timeout_s, f"all {kind}", log)


def wait_http_ok(namespace: str, service: str, port: str | int, path: str, kubeconfig: str | None,
                 timeout_s: int = 300, log: Callable[[str], None] = print) -> str:
    def check() -> tuple[bool, str]:
        ok, body = api_proxy_get(namespace, service, port, path, kubeconfig)
        return ok, (body[:200] if body else "no response")

    return wait_until(check, timeout_s, f"http {service}.{namespace}:{port}/{path.lstrip('/')}", log)


def wait_service_endpoints(namespace: str, service: str, kubeconfig: str | None,
                           timeout_s: int = 300, log: Callable[[str], None] = print) -> None:
    def check() -> tuple[bool, str]:
        obj = get_json(["get", "endpoints", service, "-n", namespace], kubeconfig)
        addrs = [a for s in (obj or {}).get("subsets") or [] for a in s.get("addresses") or []]
        return bool(addrs), f"{len(addrs)} ready endpoint(s)"

    wait_until(check, timeout_s, f"endpoints {namespace}/{service}", log)


def loadbalancer_ip(namespace: str, kubeconfig: str | None) -> str | None:
    """Address of the first LoadBalancer Service in ``namespace`` that has one, else None."""
    for s in items(["get", "svc", "-n", namespace], kubeconfig):
        if (s.get("spec") or {}).get("type") != "LoadBalancer":
            continue
        for endpoint in ((s.get("status") or {}).get("loadBalancer") or {}).get("ingress") or []:
            if endpoint.get("ip") or endpoint.get("hostname"):
                return endpoint.get("ip") or endpoint.get("hostname")
    return None


def wait_loadbalancer_ip(namespace: str, kubeconfig: str | None, timeout_s: int = 600,
                         log: Callable[[str], None] = print) -> str:
    """First LoadBalancer Service in ``namespace`` that has an ingress IP or hostname."""
    def check() -> tuple[bool, str]:
        svcs = [s for s in items(["get", "svc", "-n", namespace], kubeconfig)
                if (s.get("spec") or {}).get("type") == "LoadBalancer"]
        if not svcs:
            return False, "no LoadBalancer service yet"
        for s in svcs:
            ing = ((s.get("status") or {}).get("loadBalancer") or {}).get("ingress") or []
            if ing:
                return True, ing[0].get("ip") or ing[0].get("hostname", "")
        return False, "waiting for the cloud load balancer address"

    return wait_until(check, timeout_s, f"load balancer in {namespace}", log)


# --------------------------------------------------------------------------- helpers


def replace_unready_old_revision_pods(namespace: str, kubeconfig: str | None,
                                      log: Callable[[str], None] = print) -> list[str]:
    """Delete StatefulSet pods that never became Ready and still run the previous revision.

    A StatefulSet does not roll a pod that is not Ready (Kubernetes "forced rollback"), so a
    crash-looping pod would keep the broken spec forever after an upgrade. Returns deleted pods.
    """
    deleted = []
    for sts in items(["get", "statefulset", "-n", namespace], kubeconfig):
        status = sts.get("status") or {}
        update_rev = status.get("updateRevision")
        if not update_rev or update_rev == status.get("currentRevision"):
            continue
        selector = ((sts.get("spec") or {}).get("selector") or {}).get("matchLabels") or {}
        label = ",".join(f"{k}={v}" for k, v in selector.items())
        if not label:
            continue
        for pod in items(["get", "pod", "-n", namespace, "-l", label], kubeconfig):
            meta = pod.get("metadata") or {}
            if (meta.get("labels") or {}).get("controller-revision-hash") == update_rev:
                continue
            if (condition(pod, "Ready") or {}).get("status") == "True":
                continue
            name = meta.get("name", "")
            if kubectl(["delete", "pod", name, "-n", namespace, "--wait=false"], kubeconfig).returncode == 0:
                log(f"      replaced {namespace}/{name}: it never became Ready on the previous revision")
                deleted.append(name)
    return deleted


def _ts(value: str) -> float:
    if not value:
        return time.time()
    from datetime import datetime
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return time.time()


def _indent(text: str) -> str:
    return "\n".join(f"      | {line[:300]}" for line in text.splitlines()[-10:])

"""What each service needs before it can deploy, and what "ready" means after it deployed.

The phase 4/5 runners call ``blocked_by`` before a service and ``run_gate`` after its
``run()`` returned. A service is marked deployed only when its gate passed. When a service it
depends on failed or was not deployed, it is skipped with the reason instead of failing later
with a confusing error.

Dependencies come from what the service's templates use:
  ExternalSecret            -> 1.0_secret_operator (Vault + External Secrets)
  Certificate/ClusterIssuer -> 2.0_cert_manager
  IngressRoute/Middleware/ServersTransport -> 4.0_traefik_lb (Traefik CRDs)
  per-service DB users      -> 5.0_stackgres_postgresql
  OIDC clients              -> 9.0_idp_sso_manager
Phase 5 runs only after phase 4 completed, so data services list in-phase dependencies only.
"""
from __future__ import annotations

import base64
from typing import Callable

from utils import readiness as r
from utils.vault_structure_sync import root_token

DEPENDS_ON: dict[str, list[str]] = {
    # phase 4
    "2.0_cert_manager": ["1.0_secret_operator"],
    "3.0_external_dns": ["1.0_secret_operator"],
    "4.0_traefik_lb": ["2.0_cert_manager"],
    "5.0_stackgres_postgresql": ["1.0_secret_operator", "4.0_traefik_lb"],
    "6.0_services_metrics": ["1.0_secret_operator"],
    "7.0_services_monitoring": ["1.0_secret_operator", "2.0_cert_manager", "5.0_stackgres_postgresql"],
    "9.0_idp_sso_manager": ["1.0_secret_operator", "2.0_cert_manager", "5.0_stackgres_postgresql"],
    # phase 5
    "3.0_data_cicd_workflows": ["2.0_object_storage_operator"],
    "4.0_data_replication": ["2.0_object_storage_operator"],
    "12.0_control_plane": ["2.0_object_storage_operator"],
}

NAMESPACE_TIMEOUT_S = 1200   # includes a node pool scale-up
GATE_TIMEOUT_S = 600


def blocked_by(service_file: str, failed: set[str], is_deployed: Callable[[str], bool]) -> str | None:
    """Reason the service cannot deploy now, or None."""
    for dep in DEPENDS_ON.get(service_file, []):
        if dep in failed:
            return f"{dep} failed in this run"
        if not is_deployed(dep):
            return f"{dep} is not deployed"
    return None


def run_gate(service_file: str, service, log: Callable[[str], None] = print,
             since: float | None = None) -> None:
    """Raise ``readiness.GateError`` when the service is not ready."""
    ns, kc = service.namespace, service.kube_config
    log(f"   🔎 Checking {service_file} is ready...")
    specific = SPECIFIC_GATES.get(service_file)
    if specific:
        specific(service, ns, kc, log)
    r.wait_namespace_converged(ns, kc, NAMESPACE_TIMEOUT_S, log, since)
    log(f"   ✅ {service_file} is ready")


# --------------------------------------------------------------------------- specific gates


def _vault_exec(kc: str, ns: str, command: str) -> str:
    """Run a vault CLI command in vault-0 with the root token passed on stdin."""
    script = f'read -r T; export VAULT_TOKEN="$T"; {command}'
    res = r.kubectl(["exec", "-i", "vault-0", "-n", ns, "--", "sh", "-c", script], kc,
                    stdin=root_token(kc, ns) + "\n")
    if res.returncode != 0:
        raise r.GateError(f"vault command failed: {(res.stderr or res.stdout).strip()[:300]}")
    return res.stdout


def _gate_secret_operator(service, ns, kc, log):
    def unsealed():
        ok, body = r.api_proxy_get(ns, "vault", 8200, "v1/sys/health", kc)
        return ok, "initialized and unsealed" if ok else (body[:120] or "sealed or not initialized")
    r.wait_until(unsealed, GATE_TIMEOUT_S, "vault unsealed", log)
    for job in ("vault-auth-config", "vault-populator"):
        r.wait_job_complete(ns, job, kc, GATE_TIMEOUT_S, log)

    def kv_mounted():
        mounts = _vault_exec(kc, ns, "vault secrets list -format=json")
        return '"secret/"' in mounts, "secret/ KV mount present" if '"secret/"' in mounts else "secret/ not mounted"
    r.wait_until(kv_mounted, 120, "vault secret/ mount", log)
    r.wait_condition("clustersecretstore/vault-backend", kc, timeout_s=GATE_TIMEOUT_S, log=log)


def _gate_cert_manager(service, ns, kc, log):
    r.wait_service_endpoints(ns, "cert-manager-webhook", kc, GATE_TIMEOUT_S, log)
    r.wait_all_ready("clusterissuers.cert-manager.io", kc, timeout_s=GATE_TIMEOUT_S, log=log)


def _gate_traefik(service, ns, kc, log):
    ip = r.wait_loadbalancer_ip(ns, kc, GATE_TIMEOUT_S, log)
    log(f"      load balancer address: {ip}")
    reserved = getattr(service, "external_ip", None)
    if getattr(service, "cloud_provider", None) in ("gcp", "self-managed") and reserved and ip != reserved:
        def on_reserved_ip():
            current = r.loadbalancer_ip(ns, kc)
            return current == reserved, f"load balancer uses {current}, waiting for the reserved IP {reserved}"
        r.wait_until(on_reserved_ip, GATE_TIMEOUT_S, "Traefik load balancer on the reserved IP", log)


# CREATE DATABASE of a database that already exists (re-run on an existing install).
DUPLICATE_DATABASE = "42P04"


def _current_sgscript_entries(cluster, ns, kc):
    """(script id, version) pairs each managed-SQL entry of the cluster still runs, keyed by entry id.

    The cluster status keeps results of script entries that were removed later; those must not
    fail the gate. Returns None when an SGScript cannot be read, so the gate keeps every failure."""
    entries = {}
    for ref in ((cluster.get("spec") or {}).get("managedSql") or {}).get("scripts") or []:
        script = r.get_json(["get", "sgscript", ref.get("sgScript", ""), "-n", ns], kc)
        if script is None:
            return None
        entries[ref.get("id")] = {(s.get("id"), s.get("version")) for s in (script.get("spec") or {}).get("scripts") or []}
    return entries


def _gate_stackgres(service, ns, kc, log):
    r.wait_job_complete(ns, "create-database-init-script", kc, GATE_TIMEOUT_S, log)

    def scripts_done():
        cluster = r.get_json(["get", "sgcluster", "fast2dev-global-psql", "-n", ns], kc)
        if cluster is None:
            return False, "SGCluster not found yet"
        runs = ((cluster.get("status") or {}).get("managedSql") or {}).get("scripts") or []
        current = _current_sgscript_entries(cluster, ns, kc)
        def live_failures(run):
            return [s for s in run.get("scripts") or [] if s.get("failure")
                    and (current is None or (s.get("id"), s.get("version")) in current.get(run.get("id"), set()))]

        failed = [s.get("failure", "") for run in runs
                  if run.get("failedAt") and run.get("failedAt") > (run.get("completedAt") or "")
                  for s in live_failures(run) if s.get("failureCode") != DUPLICATE_DATABASE]
        if failed:
            raise r.GateError("database init script failed: " + " | ".join(failed)[:500])
        expected = len(((cluster.get("spec") or {}).get("managedSql") or {}).get("scripts") or [])
        def duplicate_only(run):
            fails = live_failures(run)
            return bool(fails) and all(s.get("failureCode") == DUPLICATE_DATABASE for s in fails)

        done = [run for run in runs if run.get("completedAt") or (run.get("failedAt") and duplicate_only(run))]
        return (len(done) >= expected and expected > 0), f"{len(done)}/{expected} managed SQL scripts completed"
    r.wait_until(scripts_done, GATE_TIMEOUT_S, "database init scripts", log)

    users = []
    for sec in r.items(["get", "secrets", "-n", ns], kc):
        if sec["metadata"]["name"].endswith("-database-secrets") and "username" in (sec.get("data") or {}):
            users.append(base64.b64decode(sec["data"]["username"]).decode())
    if not users:
        return
    pods = r.items(["get", "pods", "-n", ns, "-l", "app=StackGresCluster"], kc)
    if not pods:
        raise r.GateError("no StackGres cluster pod")
    res = r.kubectl(["exec", pods[0]["metadata"]["name"], "-n", ns, "-c", "postgres-util", "--",
                     "psql", "-U", "postgres", "-tAc", "SELECT rolname FROM pg_roles"], kc)
    roles = set(res.stdout.split())
    missing = [u for u in users if u not in roles]
    if res.returncode != 0 or missing:
        raise r.GateError(f"database users missing: {', '.join(missing) or res.stderr.strip()[:200]}")
    log(f"      {len(users)} database users present")


def _gate_idp_sso(service, ns, kc, log):
    # Converged first: a crash-looping Keycloak is reported with its error, not as a timeout.
    r.wait_namespace_converged(ns, kc, NAMESPACE_TIMEOUT_S, log)
    svc = next((s["metadata"]["name"] for s in r.items(["get", "svc", "-n", ns], kc)
                if (s.get("spec") or {}).get("clusterIP") not in (None, "None")
                and any(p.get("port") == 80 for p in (s.get("spec") or {}).get("ports") or [])), None)
    if not svc:
        raise r.GateError("Keycloak HTTP service not found")
    realm = service.customer
    r.wait_http_ok(ns, svc, 80, f"realms/{realm}/.well-known/openid-configuration", kc, GATE_TIMEOUT_S, log)
    log(f"      realm {realm} answers OIDC discovery")
    # Vault's OIDC login is configured by a Job that waits for Keycloak. The Job removes itself
    # 24h after it completes, so a later Keycloak upgrade checks the configuration it left in Vault.
    if r.get_json(["get", "job", "vault-oidc-config", "-n", "vault"], kc) is not None:
        r.wait_job_complete("vault", "vault-oidc-config", kc, GATE_TIMEOUT_S, log)
        return
    _vault_exec(kc, "vault", "vault read auth/oidc/config >/dev/null && vault read auth/oidc/role/vault-access >/dev/null")
    log("      vault OIDC login configured (vault-oidc-config job already finished and removed)")


def _gate_data_replication(service, ns, kc, log):
    r.wait_job_complete(ns, "airbyte-db-schema-restore-job", kc, GATE_TIMEOUT_S, log)
    log("      warehouse destination registered in Airbyte")


SPECIFIC_GATES: dict[str, Callable] = {
    "1.0_secret_operator": _gate_secret_operator,
    "2.0_cert_manager": _gate_cert_manager,
    "4.0_traefik_lb": _gate_traefik,
    "5.0_stackgres_postgresql": _gate_stackgres,
    "9.0_idp_sso_manager": _gate_idp_sso,
    "4.0_data_replication": _gate_data_replication,
}

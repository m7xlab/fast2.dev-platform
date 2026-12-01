"""Run the BigQuery monitoring dbt project with settings taken from FAST2DEV_* environment variables."""
from __future__ import annotations

import base64
import json
import re
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent


_TRUE = {"1", "true", "yes", "on"}


def build_vars(env: dict[str, str] | None = None) -> dict[str, object]:
    e = os.environ if env is None else env
    get = lambda k, d="": (e.get(k) or d).strip()  # noqa: E731
    billing = get("FAST2DEV_BILLING_EXPORT_ENABLED", "false").lower() in _TRUE
    project = get("FAST2DEV_BQ_PROJECT")
    marts_dataset = f'{get("FAST2DEV_BQ_DATASET", "fast2dev_monitoring")}_bigquery_usage'
    project_ids = [p.strip() for p in get("FAST2DEV_BILLING_EXPORT_PROJECT_IDS", project).split(",") if p.strip()]
    audit = get("FAST2DEV_AUDIT_LOGS_ENABLED", "false").lower() in _TRUE
    return {
        "bq_region": get("FAST2DEV_BQ_REGION"),
        "lookback_window_days": int(get("FAST2DEV_LOOKBACK_WINDOW_DAYS", "30")),
        "use_flat_pricing": get("FAST2DEV_USE_FLAT_PRICING", "false").lower() in _TRUE,
        "per_billed_tb_price": float(get("FAST2DEV_PER_BILLED_TB_PRICE", "6.25")),
        "report_time_zone": get("FAST2DEV_REPORT_TIME_ZONE", "UTC"),
        "report_time_zone_label": get("FAST2DEV_REPORT_TIME_ZONE_LABEL"),
        "enable_gcp_billing_export": billing,
        "billing_export_source_project": get("FAST2DEV_BILLING_EXPORT_PROJECT"),
        "billing_export_source_dataset": get("FAST2DEV_BILLING_EXPORT_DATASET"),
        "billing_export_source_table": get("FAST2DEV_BILLING_EXPORT_TABLE"),
        "billing_export_project_ids": project_ids,
        "gcp_billing_export_storage_project": project if billing else "",
        "gcp_billing_export_dataset": marts_dataset if billing else "",
        "gcp_billing_export_table": "fast2dev_bq_billing_export" if billing else "",
        "enable_gcp_bigquery_audit_logs": audit,
        "should_combine_audit_logs_and_information_schema": audit,
        "gcp_bigquery_audit_logs_storage_project": get("FAST2DEV_AUDIT_LOGS_PROJECT"),
        "gcp_bigquery_audit_logs_dataset": get("FAST2DEV_AUDIT_LOGS_DATASET"),
        "gcp_bigquery_audit_logs_table": get("FAST2DEV_AUDIT_LOGS_TABLE", "cloudaudit_googleapis_com_data_access"),
    }


def _keyfile() -> str:
    path = os.environ.get("FAST2DEV_GCP_KEYFILE")
    if path:
        return path
    secret_file = Path(os.environ.get("FAST2DEV_GCP_SA_SECRET_FILE", "/fast2dev/secrets/bigquery/DBT_DEPLOY_GCP_SA_SECRET"))
    raw = secret_file.read_bytes().strip()
    try:
        decoded = base64.b64decode(raw, validate=True)
        json.loads(decoded)
    except ValueError:
        decoded = raw
    fd, tmp = tempfile.mkstemp(prefix="dbt-sa-", suffix=".json")
    with os.fdopen(fd, "wb") as fh:
        fh.write(decoded)
    os.chmod(tmp, 0o600)
    return tmp


def preflight(env: dict[str, str]) -> list[str]:
    """Check the impersonated account can read everything the run needs. Returns problems found."""
    from google.auth import impersonated_credentials
    from google.cloud import bigquery
    from google.oauth2 import service_account

    scopes = ["https://www.googleapis.com/auth/cloud-platform"]
    sa = env["FAST2DEV_DBT_SA_EMAIL"]
    project = env["FAST2DEV_BQ_PROJECT"]
    region = env["FAST2DEV_BQ_REGION"]
    source = service_account.Credentials.from_service_account_file(env["FAST2DEV_GCP_KEYFILE"], scopes=scopes)
    creds = impersonated_credentials.Credentials(source_credentials=source, target_principal=sa, target_scopes=scopes)
    client = bigquery.Client(project=project, credentials=creds, location=region)
    v = build_vars(env)
    problems: list[str] = []

    def check(what: str, fn) -> None:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{sa} cannot read {what}: {str(exc).splitlines()[0][:300]}")

    dry = bigquery.QueryJobConfig(dry_run=True, use_query_cache=False)
    check(
        f"jobs metadata in project {project} (needs BigQuery Resource Viewer)",
        lambda: client.query(f"SELECT 1 FROM `region-{region}`.INFORMATION_SCHEMA.JOBS LIMIT 1", job_config=dry),
    )
    if v["enable_gcp_billing_export"]:
        table = f'{v["billing_export_source_project"]}.{v["billing_export_source_dataset"]}.{v["billing_export_source_table"]}'
        check(f"billing export {table} (needs BigQuery Data Viewer)", lambda: client.get_table(table))
    if v["enable_gcp_bigquery_audit_logs"]:
        ds = f'{v["gcp_bigquery_audit_logs_storage_project"]}.{v["gcp_bigquery_audit_logs_dataset"]}'
        check(f"audit-log dataset {ds} (needs BigQuery Data Viewer)", lambda: client.get_dataset(ds))
    return problems


def report(env: dict[str, str], status: str, problems: list[str], started: float) -> None:
    url, token = env.get("FAST2DEV_WARM_URL"), env.get("FAST2DEV_WARM_TOKEN")
    if not url or not token:
        return
    body = json.dumps({
        "status": status,
        "problems": problems,
        "duration_seconds": round(time.time() - started, 1),
        "billing_export_enabled": build_vars(env)["enable_gcp_billing_export"],
    }).encode()
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/json", "X-Warm-Token": token},
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            print(f"+ reported {status} to control plane ({resp.status})", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"! could not report to control plane: {exc}", flush=True)


def main(argv: list[str]) -> int:
    started = time.time()
    commands = argv or ["build"]
    env = dict(os.environ)
    env["FAST2DEV_GCP_KEYFILE"] = _keyfile()
    env.setdefault("DBT_PROFILES_DIR", str(PROJECT_DIR))
    if commands[0] in {"build", "run"} and os.environ.get("FAST2DEV_SKIP_PREFLIGHT", "").lower() not in _TRUE:
        problems = preflight(env)
        if problems:
            for p in problems:
                print(f"! {p}", flush=True)
            report(env, "failed", problems, started)
            return 2
    rc = run_dbt(env, commands)
    if commands[0] in {"build", "run"}:
        report(env, "ok" if rc == 0 else "failed", [] if rc == 0 else [f"dbt {commands[0]} exited with {rc}"], started)
    return rc


# dbt_bigquery_monitoring 0.27.0 groups repeated queries by fingerprint. Tables built by an
# older version keep the old grain until these models are fully refreshed once.
GRAIN_REFRESH_MODELS = (
    "jobs_costs_incremental",
    "most_repeated_jobs",
    "materialization_candidates",
    "compute_rollup_per_minute",
    "compute_rollup_per_hour",
)


def _dbt(step: list[str], dbt_vars: str) -> list[str]:
    cmd = ["dbt", *step, "--project-dir", str(PROJECT_DIR)]
    if step[0] != "deps":
        cmd += ["--vars", dbt_vars]
    return cmd


def grain_state(env: dict[str, str], dbt_vars: str) -> str:
    """'absent', 'current' or 'old' for the package tables; 'unknown' when the check fails."""
    result = subprocess.run(_dbt(["run-operation", "fast2dev_monitoring_grain"], dbt_vars),
                            env=env, cwd=PROJECT_DIR, capture_output=True, text=True)
    match = re.search(r"FAST2DEV_GRAIN=(\w+)", result.stdout or "")
    return match.group(1) if result.returncode == 0 and match else "unknown"


def run_dbt(env: dict[str, str], commands: list[str]) -> int:
    dbt_vars = json.dumps(build_vars(env))
    building = commands[0] in {"build", "run"}
    if not (PROJECT_DIR / "dbt_packages" / "dbt_bigquery_monitoring").is_dir():
        print("+ dbt deps", flush=True)
        rc = subprocess.call(_dbt(["deps"], dbt_vars), env=env, cwd=PROJECT_DIR)
        if rc != 0:
            return rc
    steps: list[list[str]] = []
    if build_vars(env)["enable_gcp_billing_export"] and building:
        steps.append(["run", "--select", "fast2dev_bq_billing_export"])
    if building:
        state = grain_state(env, dbt_vars)
        print(f"+ monitoring tables: {state}", flush=True)
        if state == "old":
            steps.append(["run", "--select", *GRAIN_REFRESH_MODELS, "--full-refresh"])
        elif state == "unknown":
            print("! could not read the monitoring table labels; building without a full refresh", flush=True)
    steps.append(commands)
    for step in steps:
        cmd = _dbt(step, dbt_vars)
        print("+", " ".join(cmd[:2] + (["--full-refresh"] if "--full-refresh" in step else [])), flush=True)
        rc = subprocess.call(cmd, env=env, cwd=PROJECT_DIR)
        if rc != 0:
            return rc
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

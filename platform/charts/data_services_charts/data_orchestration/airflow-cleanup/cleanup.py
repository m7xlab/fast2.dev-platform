#!/usr/bin/env python3
"""
Airflow History Cleanup
=======================
Two-phase cleanup for Apache Airflow:

  Phase 1 — Airflow DB clean
    Exec into a randomly selected data-orchestration-worker pod and run:
      airflow db clean --clean-before-timestamp <cutoff> --skip-archive -y
    This cleans dag_run, task_instance, xcom, log, job, sla_miss, and other
    Airflow metadata tables without requiring direct DB credentials here.

  Phase 2 — MinIO artifact cleanup
    List all objects under MINIO_PREFIX in MINIO_BUCKET and delete any whose
    LastModified timestamp is older than the retention cutoff.

Environment variables (all sourced from K8s secrets / configmaps):

  Required:
    AIRFLOW_CONN_AWS       - Airflow AWS connection string (contains MinIO creds + endpoint)
                             Format: aws://<access_key>:<secret_key>@/?endpoint_url=<url>

  Optional (configmap defaults):
    RETENTION_DAYS         - Delete records/objects older than N days (default: 92)
    BATCH_SIZE             - Objects per MinIO delete batch, max 1000 (default: 500)
    DRY_RUN                - "true" to log without deleting (default: true)
    LOG_LEVEL              - DEBUG / INFO / WARNING (default: INFO)
    ENABLE_DB_CLEAN        - "true" to run airflow db clean phase (default: true)
    ENABLE_MINIO_CLEAN     - "true" to run MinIO cleanup phase (default: true)
    AIRFLOW_NAMESPACE      - K8s namespace where worker pods live (default: data-orchestration)
    AIRFLOW_WORKER_LABEL   - Label selector for worker pods (default: component=worker,tier=airflow)
    AIRFLOW_WORKER_CONTAINER - Container name inside worker pod to exec into (default: worker)
    MINIO_BUCKET           - MinIO bucket name (default: airflow-bucket)
    MINIO_PREFIX           - Prefix to scan for cleanup (default: airflow/)
"""

import os
import sys
import time
import random
import logging
import urllib.parse
from datetime import datetime, timezone, timedelta
from dataclasses import dataclass, field

import boto3
import botocore
from botocore.client import Config as BotocoreConfig
from kubernetes import client as k8s_client, config as k8s_config
from kubernetes.stream import stream as k8s_stream
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table
from rich.panel import Panel
from rich import box

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()

logging.basicConfig(
    level=LOG_LEVEL,
    format="%(message)s",
    datefmt="[%X]",
    handlers=[RichHandler(rich_tracebacks=True, markup=True)],
)
log = logging.getLogger("airflow-cleanup")
console = Console()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _require_env(key: str) -> str:
    val = os.environ.get(key, "").strip()
    if not val:
        log.error(f"Required environment variable [bold]{key}[/bold] is not set")
        sys.exit(1)
    return val


def _parse_airflow_conn_aws(conn_str: str) -> tuple[str, str, str]:
    """
    Parse an Airflow AWS connection URI and return (access_key, secret_key, endpoint_url).

    Expected format:
      aws://<access_key>:<secret_key>@/?endpoint_url=<url-encoded-endpoint>
    """
    parsed = urllib.parse.urlparse(conn_str)
    access_key = urllib.parse.unquote(parsed.username or "")
    secret_key = urllib.parse.unquote(parsed.password or "")
    qs = urllib.parse.parse_qs(parsed.query)
    endpoint_url = qs.get("endpoint_url", [""])[0]
    endpoint_url = urllib.parse.unquote(endpoint_url)

    if not access_key or not secret_key or not endpoint_url:
        log.error(
            "AIRFLOW_CONN_AWS could not be parsed. "
            "Expected: aws://<access_key>:<secret_key>@/?endpoint_url=<url>"
        )
        sys.exit(1)

    return access_key, secret_key, endpoint_url


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

@dataclass
class Config:
    # MinIO / S3 — parsed from AIRFLOW_CONN_AWS
    minio_access_key: str = field(default="")
    minio_secret_key: str = field(default="")
    minio_endpoint: str = field(default="")

    # MinIO target
    minio_bucket: str = field(default_factory=lambda: os.environ.get("MINIO_BUCKET", "airflow-bucket"))
    minio_prefix: str = field(default_factory=lambda: os.environ.get("MINIO_PREFIX", "airflow/"))

    # K8s / Airflow
    airflow_namespace: str = field(default_factory=lambda: os.environ.get("AIRFLOW_NAMESPACE", "data-orchestration"))
    worker_label_selector: str = field(default_factory=lambda: os.environ.get("AIRFLOW_WORKER_LABEL", "component=worker,tier=airflow"))
    worker_container: str = field(default_factory=lambda: os.environ.get("AIRFLOW_WORKER_CONTAINER", "worker"))

    # Cleanup behaviour
    retention_days: int = field(default_factory=lambda: int(os.environ.get("RETENTION_DAYS", "92")))
    batch_size: int = field(default_factory=lambda: min(int(os.environ.get("BATCH_SIZE", "500")), 1000))
    dry_run: bool = field(default_factory=lambda: os.environ.get("DRY_RUN", "true").lower() == "true")

    # Feature flags
    enable_db_clean: bool = field(default_factory=lambda: os.environ.get("ENABLE_DB_CLEAN", "true").lower() == "true")
    enable_minio_clean: bool = field(default_factory=lambda: os.environ.get("ENABLE_MINIO_CLEAN", "true").lower() == "true")

    def __post_init__(self) -> None:
        conn_str = _require_env("AIRFLOW_CONN_AWS")
        self.minio_access_key, self.minio_secret_key, self.minio_endpoint = _parse_airflow_conn_aws(conn_str)


# ---------------------------------------------------------------------------
# Stats
# ---------------------------------------------------------------------------

@dataclass
class CleanupStats:
    db_clean_ran: bool = False
    db_clean_exit_code: int = -1
    minio_objects_scanned: int = 0
    minio_objects_deleted: int = 0
    minio_objects_failed: int = 0
    errors: list = field(default_factory=list)


# ---------------------------------------------------------------------------
# Phase 1: Airflow DB clean via kubectl exec
# ---------------------------------------------------------------------------

def _select_worker_pod(cfg: Config) -> str:
    """Return the name of a randomly selected Running worker pod."""
    v1 = k8s_client.CoreV1Api()
    pods = v1.list_namespaced_pod(
        namespace=cfg.airflow_namespace,
        label_selector=cfg.worker_label_selector,
    )
    running = [
        p.metadata.name
        for p in pods.items
        if p.status.phase == "Running"
        and all(cs.ready for cs in (p.status.container_statuses or []))
    ]
    if not running:
        raise RuntimeError(
            f"No Running/Ready worker pods found in {cfg.airflow_namespace} "
            f"with selector '{cfg.worker_label_selector}'"
        )
    chosen = random.choice(running)
    log.info(f"  🎲  Selected worker pod: [bold]{chosen}[/bold] (from {len(running)} available)")
    return chosen


def run_airflow_db_clean(cfg: Config, stats: CleanupStats, cutoff: datetime) -> None:
    """
    Exec `airflow db clean` in a randomly chosen worker pod.

    The command issued:
      airflow db clean --clean-before-timestamp <ISO8601> --skip-archive -y

    --skip-archive: do not write deleted rows to archive tables (full cleanup).
    -y: skip interactive confirmation prompt.
    """
    log.info("🗄️  Phase 1: Airflow DB clean")

    cutoff_str = cutoff.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    command = [
        "airflow", "db", "clean",
        "--clean-before-timestamp", cutoff_str,
        "--skip-archive",
        "-y",
    ]

    if cfg.dry_run:
        # Airflow's own dry run reports the rows it would delete and also
        # proves the pod lookup, the exec permission and database access.
        command.append("--dry-run")
        log.info("  🔍 [DRY-RUN] Running airflow db clean with --dry-run")

    try:
        k8s_config.load_incluster_config()
    except k8s_config.ConfigException:
        # Fallback for local dev / testing with kubeconfig
        k8s_config.load_kube_config()

    pod_name = _select_worker_pod(cfg)
    log.info(f"  ▶️   Executing: {' '.join(command)}")

    resp = k8s_stream(
        k8s_client.CoreV1Api().connect_get_namespaced_pod_exec,
        pod_name,
        cfg.airflow_namespace,
        command=command,
        container=cfg.worker_container,
        stderr=True,
        stdin=False,
        stdout=True,
        tty=False,
        _preload_content=False,
    )

    stdout_lines = []
    stderr_lines = []

    while resp.is_open():
        resp.update(timeout=1)
        if resp.peek_stdout():
            line = resp.read_stdout()
            stdout_lines.append(line)
            for l in line.splitlines():
                log.info(f"  [worker] {l}")
        if resp.peek_stderr():
            line = resp.read_stderr()
            stderr_lines.append(line)
            for l in line.splitlines():
                log.warning(f"  [worker stderr] {l}")

    exit_code = resp.returncode
    stats.db_clean_ran = True
    stats.db_clean_exit_code = exit_code

    if exit_code == 0:
        log.info(f"  ✅  airflow db clean completed (exit code: {exit_code})")
    else:
        msg = f"airflow db clean exited with code {exit_code}"
        log.error(f"  ❌  {msg}")
        stats.errors.append(msg)


# ---------------------------------------------------------------------------
# Phase 2: MinIO artifact cleanup
# ---------------------------------------------------------------------------

def _get_s3_client(cfg: Config):
    return boto3.client(
        "s3",
        endpoint_url=cfg.minio_endpoint,
        aws_access_key_id=cfg.minio_access_key,
        aws_secret_access_key=cfg.minio_secret_key,
        config=BotocoreConfig(signature_version="s3v4"),
        region_name="us-east-1",  # required by boto3, ignored by MinIO
    )


def _flush_delete_batch(s3, cfg: Config, objects: list[dict], stats: CleanupStats) -> None:
    if cfg.dry_run:
        log.info(f"  🔍 [DRY-RUN] Would delete {len(objects)} MinIO objects")
        stats.minio_objects_deleted += len(objects)
        return
    try:
        resp = s3.delete_objects(
            Bucket=cfg.minio_bucket,
            Delete={"Objects": objects, "Quiet": True},
        )
        deleted = len(objects) - len(resp.get("Errors", []))
        stats.minio_objects_deleted += deleted
        for err in resp.get("Errors", []):
            log.warning(f"  ⚠️  MinIO delete error: {err['Key']} → {err['Message']}")
            stats.minio_objects_failed += 1
    except botocore.exceptions.ClientError as e:
        log.error(f"  ❌  MinIO batch delete failed: {e}")
        stats.minio_objects_failed += len(objects)
        stats.errors.append(str(e))


def run_minio_cleanup(cfg: Config, stats: CleanupStats, cutoff: datetime) -> None:
    """
    Scan all objects under MINIO_PREFIX and delete those older than cutoff.
    Uses pagination to handle large buckets efficiently.
    """
    log.info(
        f"🪣  Phase 2: MinIO cleanup "
        f"[bold]{cfg.minio_bucket}/{cfg.minio_prefix}[/bold] "
        f"(cutoff: {cutoff.date()})"
    )

    s3 = _get_s3_client(cfg)

    # Verify bucket is accessible
    try:
        s3.head_bucket(Bucket=cfg.minio_bucket)
    except Exception as e:
        msg = f"MinIO bucket '{cfg.minio_bucket}' not accessible: {e}"
        log.error(f"  ❌  {msg}")
        stats.errors.append(msg)
        return

    paginator = s3.get_paginator("list_objects_v2")
    to_delete: list[dict] = []
    last_log_at = time.monotonic()
    LOG_INTERVAL_SECS = 30

    for page in paginator.paginate(Bucket=cfg.minio_bucket, Prefix=cfg.minio_prefix):
        for obj in page.get("Contents", []):
            stats.minio_objects_scanned += 1
            # boto3 returns timezone-aware datetime
            if obj["LastModified"] < cutoff:
                to_delete.append({"Key": obj["Key"]})

        if len(to_delete) >= cfg.batch_size:
            _flush_delete_batch(s3, cfg, to_delete, stats)
            to_delete = []

        now = time.monotonic()
        if now - last_log_at >= LOG_INTERVAL_SECS:
            log.info(
                f"  ⏳  Scanned {stats.minio_objects_scanned} objects, "
                f"deleted {stats.minio_objects_deleted} so far…"
            )
            last_log_at = now

    if to_delete:
        _flush_delete_batch(s3, cfg, to_delete, stats)

    log.info(
        f"  ✅  MinIO scan complete: "
        f"scanned={stats.minio_objects_scanned} "
        f"deleted={stats.minio_objects_deleted} "
        f"failed={stats.minio_objects_failed}"
        + (" [DRY-RUN]" if cfg.dry_run else "")
    )


# ---------------------------------------------------------------------------
# Summary report
# ---------------------------------------------------------------------------

def print_summary(cfg: Config, stats: CleanupStats, duration_secs: float) -> None:
    mode = "[bold yellow]DRY-RUN[/bold yellow]" if cfg.dry_run else "[bold green]LIVE[/bold green]"

    table = Table(box=box.ROUNDED, show_header=True, header_style="bold cyan")
    table.add_column("Phase / Resource", style="dim")
    table.add_column("Result", justify="right", style="bold")

    if cfg.enable_db_clean:
        if cfg.dry_run:
            table.add_row("airflow db clean", "[yellow]skipped (DRY-RUN)[/yellow]")
        elif stats.db_clean_ran:
            status = "[green]✅ success[/green]" if stats.db_clean_exit_code == 0 else f"[red]❌ exit {stats.db_clean_exit_code}[/red]"
            table.add_row("airflow db clean", status)

    if cfg.enable_minio_clean:
        table.add_row("MinIO objects scanned", str(stats.minio_objects_scanned))
        table.add_row("MinIO objects deleted", str(stats.minio_objects_deleted))
        if stats.minio_objects_failed:
            table.add_row("[red]MinIO delete failures[/red]", f"[red]{stats.minio_objects_failed}[/red]")

    console.print(
        Panel(
            table,
            title=f"🧹 Airflow Cleanup Summary — {mode}",
            subtitle=(
                f"retention={cfg.retention_days}d  "
                f"namespace={cfg.airflow_namespace}  "
                f"duration={duration_secs:.1f}s"
            ),
            border_style="green" if not cfg.dry_run else "yellow",
        )
    )

    if stats.errors:
        console.print("[bold red]Errors encountered:[/bold red]")
        for e in stats.errors:
            console.print(f"  ❌  {e}")

    if cfg.dry_run:
        console.print(
            "\n[bold yellow]⚠️  DRY-RUN mode — no data was deleted.[/bold yellow]\n"
            "Set [bold]DRY_RUN=false[/bold] in the ConfigMap to perform actual cleanup."
        )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    cfg = Config()
    stats = CleanupStats()
    started_at = time.monotonic()

    mode_label = "DRY-RUN" if cfg.dry_run else "LIVE"
    console.print(
        Panel(
            f"🚀 Airflow Cleanup starting\n"
            f"   Mode:          [bold]{'[yellow]' + mode_label + '[/yellow]' if cfg.dry_run else '[green]' + mode_label + '[/green]'}[/bold]\n"
            f"   Retention:     [bold]{cfg.retention_days} days[/bold]\n"
            f"   Namespace:     [bold]{cfg.airflow_namespace}[/bold]\n"
            f"   DB clean:      [bold]{'enabled' if cfg.enable_db_clean else 'disabled'}[/bold]\n"
            f"   MinIO clean:   [bold]{'enabled' if cfg.enable_minio_clean else 'disabled'}[/bold]  "
            f"bucket=[bold]{cfg.minio_bucket}[/bold] prefix=[bold]{cfg.minio_prefix}[/bold]\n"
            f"   MinIO endpoint:[bold]{cfg.minio_endpoint}[/bold]",
            border_style="blue",
        )
    )

    cutoff = datetime.now(timezone.utc) - timedelta(days=cfg.retention_days)
    log.info(f"🕐  Cutoff date: {cutoff.isoformat()}")

    if cfg.enable_db_clean:
        try:
            run_airflow_db_clean(cfg, stats, cutoff)
        except Exception as e:
            log.exception(f"❌  DB clean phase failed: {e}")
            stats.errors.append(str(e))

    if cfg.enable_minio_clean:
        try:
            run_minio_cleanup(cfg, stats, cutoff)
        except Exception as e:
            log.exception(f"❌  MinIO cleanup phase failed: {e}")
            stats.errors.append(str(e))

    duration = time.monotonic() - started_at
    print_summary(cfg, stats, duration)

    if stats.errors:
        sys.exit(1)


if __name__ == "__main__":
    main()

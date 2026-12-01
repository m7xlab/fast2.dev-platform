#!/usr/bin/env python3
"""
Airbyte History Cleanup
=======================
Deletes jobs older than RETENTION_DAYS from PostgreSQL and their log files
from MinIO/S3. Respects all foreign key constraints by deleting in the
correct order (deepest child tables first, parent last).

Runs safely alongside a live Airbyte deployment — only deletes completed
jobs (SUCCEEDED / FAILED / CANCELLED), never touches RUNNING or PENDING.

Environment variables (all sourced from K8s secrets/configmaps):
  Required:
    DATABASE_HOST        - PostgreSQL host
    DATABASE_PORT        - PostgreSQL port (default: 5432)
    DATABASE_DB          - Database name
    DATABASE_USER        - Database username
    DATABASE_PASSWORD    - Database password
    MINIO_ENDPOINT       - MinIO endpoint URL (e.g. http://minio.minio.svc.cluster.local)
    MINIO_ACCESS_KEY     - MinIO / S3 access key
    MINIO_SECRET_KEY     - MinIO / S3 secret key
    STORAGE_BUCKET_LOG   - Bucket containing job logs

  Optional:
    RETENTION_DAYS       - Delete jobs older than N days (default: 92)
    BATCH_SIZE           - Records per DB transaction (default: 100)
    BATCH_SLEEP_SECONDS  - Sleep between batches to reduce DB pressure (default: 2)
    DRY_RUN              - If "true", log actions but do NOT delete (default: true)
    LOG_LEVEL            - DEBUG / INFO / WARNING (default: INFO)
"""

import os
import sys
import time
import logging
from datetime import datetime, timezone, timedelta
from dataclasses import dataclass, field
from typing import Optional

import psycopg2
import psycopg2.extras
import boto3
import botocore
from botocore.client import Config as BotocoreConfig
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table
from rich.panel import Panel
from rich import box

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()

logging.basicConfig(
    level=LOG_LEVEL,
    format="%(message)s",
    datefmt="[%X]",
    handlers=[RichHandler(rich_tracebacks=True, markup=True)],
)
log = logging.getLogger("airbyte-cleanup")
console = Console()

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def _require_env(key: str) -> str:
    val = os.environ.get(key, "").strip()
    if not val:
        log.error(f"❌  Required environment variable [bold]{key}[/bold] is not set")
        sys.exit(1)
    return val


@dataclass
class Config:
    # Database
    db_host: str = field(default_factory=lambda: _require_env("DATABASE_HOST"))
    db_port: int = field(default_factory=lambda: int(os.environ.get("DATABASE_PORT", "5432")))
    db_name: str = field(default_factory=lambda: _require_env("DATABASE_DB"))
    db_user: str = field(default_factory=lambda: _require_env("DATABASE_USER"))
    db_password: str = field(default_factory=lambda: _require_env("DATABASE_PASSWORD"))

    # MinIO / S3
    minio_endpoint: str = field(default_factory=lambda: _require_env("MINIO_ENDPOINT"))
    minio_access_key: str = field(default_factory=lambda: _require_env("MINIO_ACCESS_KEY"))
    minio_secret_key: str = field(default_factory=lambda: _require_env("MINIO_SECRET_KEY"))
    log_bucket: str = field(default_factory=lambda: _require_env("STORAGE_BUCKET_LOG"))

    # Cleanup behaviour
    retention_days: int = field(default_factory=lambda: int(os.environ.get("RETENTION_DAYS", "92")))
    batch_size: int = field(default_factory=lambda: int(os.environ.get("BATCH_SIZE", "100")))
    batch_sleep: float = field(default_factory=lambda: float(os.environ.get("BATCH_SLEEP_SECONDS", "2")))
    dry_run: bool = field(default_factory=lambda: os.environ.get("DRY_RUN", "true").lower() == "true")

# ---------------------------------------------------------------------------
# Stats tracking
# ---------------------------------------------------------------------------

@dataclass
class CleanupStats:
    jobs_deleted: int = 0
    attempts_deleted: int = 0
    sync_stats_deleted: int = 0
    stream_stats_deleted: int = 0
    stream_attempt_metadata_deleted: int = 0
    normalization_summaries_deleted: int = 0
    stream_statuses_deleted: int = 0
    retry_states_deleted: int = 0
    connection_timeline_events_deleted: int = 0
    observability_jobs_stats_deleted: int = 0
    observability_stream_stats_deleted: int = 0
    workloads_deleted: int = 0
    workload_queue_deleted: int = 0
    workload_label_deleted: int = 0
    dataplane_heartbeat_log_deleted: int = 0
    minio_objects_deleted: int = 0
    minio_objects_failed: int = 0
    minio_orphans_deleted: int = 0
    minio_orphans_failed: int = 0
    batches_processed: int = 0
    errors: list = field(default_factory=list)

# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def get_db_connection(cfg: Config):
    conn = psycopg2.connect(
        host=cfg.db_host,
        port=cfg.db_port,
        dbname=cfg.db_name,
        user=cfg.db_user,
        password=cfg.db_password,
        connect_timeout=10,
    )
    # Detect PgBouncer by querying its version — vanilla Postgres will raise an error
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW pgbouncer_version")
        conn.rollback()
        log.info("  🔀  PgBouncer detected — statement_timeout will be skipped (not supported by pooler)")
    except psycopg2.Error:
        conn.rollback()
        # Vanilla Postgres — apply statement timeout as a safety net (60s per statement)
        try:
            with conn.cursor() as cur:
                cur.execute("SET statement_timeout = 60000")
            conn.commit()
            log.debug("  ⏱️  statement_timeout = 60s applied")
        except psycopg2.Error as e:
            conn.rollback()
            log.warning(f"  ⚠️  Could not set statement_timeout (non-fatal): {e}")
    return conn


def table_exists(cur, table_name: str) -> bool:
    cur.execute(
        "SELECT EXISTS(SELECT 1 FROM information_schema.tables WHERE table_name = %s)",
        (table_name,),
    )
    return cur.fetchone()[0]

# ---------------------------------------------------------------------------
# MinIO / S3 helper
# ---------------------------------------------------------------------------

def get_s3_client(cfg: Config):
    return boto3.client(
        "s3",
        endpoint_url=cfg.minio_endpoint,
        aws_access_key_id=cfg.minio_access_key,
        aws_secret_access_key=cfg.minio_secret_key,
        config=BotocoreConfig(signature_version="s3v4"),
        region_name="us-east-1",  # required by boto3, ignored by MinIO
    )


def delete_minio_logs(
    s3,
    cfg: Config,
    log_paths: list[str],
    stats: CleanupStats,
) -> None:
    """Delete log files from MinIO bucket in batches of 1000 (S3 API limit)."""
    if not log_paths:
        return

    prefix = "job-logging"
    # log_path in DB may have a leading slash (e.g. /workspace/123/0/logs.log)
    # strip it to avoid double-slash keys like job-logging//workspace/...
    objects = [{"Key": f"{prefix}/{p.lstrip('/')}"} for p in log_paths if p]

    # boto3 delete_objects accepts max 1000 per call
    chunk_size = 1000
    for i in range(0, len(objects), chunk_size):
        chunk = objects[i : i + chunk_size]
        if cfg.dry_run:
            log.info(f"  🪣  [DRY-RUN] Would delete {len(chunk)} MinIO objects")
            stats.minio_objects_deleted += len(chunk)
            continue
        try:
            resp = s3.delete_objects(
                Bucket=cfg.log_bucket,
                Delete={"Objects": chunk, "Quiet": True},
            )
            deleted_count = len(chunk) - len(resp.get("Errors", []))
            stats.minio_objects_deleted += deleted_count
            for err in resp.get("Errors", []):
                log.warning(f"  ⚠️  MinIO delete error: {err['Key']} → {err['Message']}")
                stats.minio_objects_failed += 1
        except botocore.exceptions.ClientError as e:
            log.error(f"  ❌  MinIO batch delete failed: {e}")
            stats.minio_objects_failed += len(chunk)
            stats.errors.append(str(e))

# ---------------------------------------------------------------------------
# Core cleanup logic
# ---------------------------------------------------------------------------

def cleanup_jobs(conn, s3, cfg: Config, stats: CleanupStats, cutoff: datetime) -> None:
    """
    Delete jobs older than cutoff in batches.
    Only deletes SUCCEEDED / FAILED / CANCELLED jobs — never touches active ones.
    FK deletion order: deepest child first, parent (jobs) last.
    Matches Airbyte's DbPrune.pruneJobBatch() logic exactly.
    """
    log.info(f"🗄️  Starting DB job cleanup (cutoff: {cutoff.date()}, batch: {cfg.batch_size})")

    if cfg.dry_run:
        # In dry-run mode: count once and report — do NOT loop (nothing is deleted
        # so the same rows would be returned on every iteration → infinite loop)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) FROM jobs
                WHERE created_at < %s
                  AND status IN ('succeeded', 'failed', 'cancelled')
                """,
                (cutoff,),
            )
            eligible_jobs = cur.fetchone()[0]

            cur.execute(
                """
                SELECT COUNT(*) FROM attempts a
                JOIN jobs j ON j.id = a.job_id
                WHERE j.created_at < %s
                  AND j.status IN ('succeeded', 'failed', 'cancelled')
                """,
                (cutoff,),
            )
            eligible_attempts = cur.fetchone()[0]

            cur.execute(
                """
                SELECT COUNT(*) FROM attempts a
                JOIN jobs j ON j.id = a.job_id
                WHERE j.created_at < %s
                  AND j.status IN ('succeeded', 'failed', 'cancelled')
                  AND a.log_path IS NOT NULL
                """,
                (cutoff,),
            )
            eligible_log_paths = cur.fetchone()[0]

        log.info(
            f"  🔍 [DRY-RUN] Would delete:"
            f" jobs={eligible_jobs}"
            f" attempts={eligible_attempts}"
            f" minio_log_objects={eligible_log_paths}"
        )
        stats.jobs_deleted = eligible_jobs
        stats.attempts_deleted = eligible_attempts
        stats.minio_objects_deleted = eligible_log_paths
        return

    # Live mode — loop in batches until no more eligible jobs
    while True:
        with conn:
            cur = conn.cursor()

            # Step 1 — identify a batch of eligible jobs
            cur.execute(
                """
                SELECT id FROM jobs
                WHERE created_at < %s
                  AND status IN ('succeeded', 'failed', 'cancelled')
                ORDER BY created_at ASC
                LIMIT %s
                """,
                (cutoff, cfg.batch_size),
            )
            job_ids = [row[0] for row in cur.fetchall()]

            if not job_ids:
                log.info("  ✅  No more eligible jobs found")
                return

            stats.batches_processed += 1
            log.info(f"  📦  Batch {stats.batches_processed}: {len(job_ids)} jobs")

            # Step 2 — collect attempt IDs + log_paths before deleting
            cur.execute(
                "SELECT id, log_path FROM attempts WHERE job_id = ANY(%s)",
                (job_ids,),
            )
            attempt_rows = cur.fetchall()
            attempt_ids = [r[0] for r in attempt_rows]
            log_paths = [r[1] for r in attempt_rows if r[1]]

            log.debug(f"    attempts={len(attempt_ids)}, log_paths={len(log_paths)}")

            # Step 3 — delete child tables of attempts (FK → attempts.id)
            if attempt_ids:
                for table in [
                    "sync_stats",
                    "stream_stats",
                    "stream_attempt_metadata",
                    "normalization_summaries",
                ]:
                    cur.execute(
                        f"DELETE FROM {table} WHERE attempt_id = ANY(%s)",
                        (attempt_ids,),
                    )
                    n = cur.rowcount
                    log.debug(f"    {table}: -{n}")
                    attr = f"{table}_deleted"
                    setattr(stats, attr, getattr(stats, attr, 0) + n)

                cur.execute("DELETE FROM attempts WHERE job_id = ANY(%s)", (job_ids,))
                stats.attempts_deleted += cur.rowcount

            # Step 4 — delete child tables of jobs (FK → jobs.id)
            cur.execute("DELETE FROM stream_statuses WHERE job_id = ANY(%s)", (job_ids,))
            stats.stream_statuses_deleted += cur.rowcount

            cur.execute("DELETE FROM retry_states WHERE job_id = ANY(%s)", (job_ids,))
            stats.retry_states_deleted += cur.rowcount

            if table_exists(cur, "data_worker_usage_reservation"):
                cur.execute(
                    "DELETE FROM data_worker_usage_reservation WHERE job_id = ANY(%s)",
                    (job_ids,),
                )

            # Airbyte 2.x keeps per-job observability rows without a FK to jobs.
            for table in ("observability_stream_stats", "observability_jobs_stats"):
                if table_exists(cur, table):
                    cur.execute(f"DELETE FROM {table} WHERE job_id = ANY(%s)", (job_ids,))
                    attr = f"{table}_deleted"
                    setattr(stats, attr, getattr(stats, attr) + cur.rowcount)

            # Step 4b — delete connection_timeline_event rows that reference these
            # jobs via summary->>'jobId'. No FK exists, but leaving them causes the
            # UI to call get_without_logs for a deleted job → HTTP 500.
            job_ids_str = [str(j) for j in job_ids]
            cur.execute(
                """
                DELETE FROM connection_timeline_event
                WHERE (summary->>'jobId')::bigint = ANY(%s::bigint[])
                """,
                (job_ids_str,),
            )
            n = cur.rowcount
            stats.connection_timeline_events_deleted += n
            log.debug(f"    connection_timeline_event (job-linked): -{n}")

            # Step 5 — delete jobs (parent, last)
            cur.execute("DELETE FROM jobs WHERE id = ANY(%s)", (job_ids,))
            stats.jobs_deleted += cur.rowcount

        # Step 6 — clean MinIO logs for this batch (outside DB transaction)
        if log_paths:
            delete_minio_logs(s3, cfg, log_paths, stats)

        log.info(f"  ✅  Batch {stats.batches_processed} done")

        if cfg.batch_sleep > 0:
            time.sleep(cfg.batch_sleep)


def cleanup_connection_timeline_events(conn, cfg: Config, stats: CleanupStats, cutoff: datetime) -> None:
    """
    connection_timeline_event has no FK relations — standalone table.
    Safe to delete in large batches with no sleep between them.
    Airbyte deletes this in a single statement; we batch at 5000 to avoid
    long-running transactions while still being fast.
    """
    log.info("🗄️  Cleaning connection_timeline_event table")

    if cfg.dry_run:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM connection_timeline_event WHERE created_at < %s",
                (cutoff,),
            )
            count = cur.fetchone()[0]
        log.info(f"  🔍 [DRY-RUN] Would delete {count} connection_timeline_event rows")
        stats.connection_timeline_events_deleted = count
        return

    batch_num = 0
    last_log_at = time.monotonic()
    LOG_INTERVAL_SECS = 30  # emit a progress line at least every 30 s

    while True:
        with conn:
            cur = conn.cursor()
            cur.execute(
                """
                DELETE FROM connection_timeline_event
                WHERE id IN (
                    SELECT id FROM connection_timeline_event
                    WHERE created_at < %s
                    LIMIT %s
                )
                """,
                (cutoff, cfg.batch_size),
            )
            deleted = cur.rowcount
            stats.connection_timeline_events_deleted += deleted

        if deleted == 0:
            break

        batch_num += 1
        now = time.monotonic()
        if now - last_log_at >= LOG_INTERVAL_SECS:
            log.info(
                f"  ⏳  connection_timeline_event: batch {batch_num}"
                f" — {stats.connection_timeline_events_deleted} rows deleted so far…"
            )
            last_log_at = now

        if cfg.batch_sleep > 0:
            time.sleep(cfg.batch_sleep)

    log.info(f"  ✅  Deleted {stats.connection_timeline_events_deleted} connection_timeline_event rows")

# ---------------------------------------------------------------------------
# Workloads — one row per launched pod (sync, check, discover, spec).
# These are the largest tables on a busy instance and Airbyte never prunes
# them. Only finished workloads are removed.
# ---------------------------------------------------------------------------

WORKLOAD_TERMINAL_STATUSES = ("success", "failure", "cancelled")


def cleanup_workloads(conn, cfg: Config, stats: CleanupStats, cutoff: datetime) -> None:
    with conn.cursor() as cur:
        if not table_exists(cur, "workload"):
            log.info("  ⏭️  workload table not present — skipping")
            return
        has_queue = table_exists(cur, "workload_queue")
        has_label = table_exists(cur, "workload_label")
    conn.commit()

    log.info("🗄️  Cleaning finished workloads")
    terminal = list(WORKLOAD_TERMINAL_STATUSES)

    if cfg.dry_run:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM workload WHERE updated_at < %s AND status::text = ANY(%s)",
                (cutoff, terminal),
            )
            count = cur.fetchone()[0]
        log.info(f"  🔍 [DRY-RUN] Would delete {count} workload rows")
        stats.workloads_deleted = count
        return

    while True:
        with conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT id FROM workload
                WHERE updated_at < %s AND status::text = ANY(%s)
                ORDER BY updated_at ASC
                LIMIT %s
                """,
                (cutoff, terminal, cfg.batch_size),
            )
            workload_ids = [row[0] for row in cur.fetchall()]
            if not workload_ids:
                break
            if has_queue:
                cur.execute("DELETE FROM workload_queue WHERE workload_id = ANY(%s)", (workload_ids,))
                stats.workload_queue_deleted += cur.rowcount
            if has_label:
                cur.execute("DELETE FROM workload_label WHERE workload_id = ANY(%s)", (workload_ids,))
                stats.workload_label_deleted += cur.rowcount
            cur.execute("DELETE FROM workload WHERE id = ANY(%s)", (workload_ids,))
            stats.workloads_deleted += cur.rowcount

        if cfg.batch_sleep > 0:
            time.sleep(cfg.batch_sleep)

    log.info(f"  ✅  Deleted {stats.workloads_deleted} workload rows")


def cleanup_dataplane_heartbeats(conn, cfg: Config, stats: CleanupStats, cutoff: datetime) -> None:
    with conn.cursor() as cur:
        present = table_exists(cur, "dataplane_heartbeat_log")
    conn.commit()
    if not present:
        return

    log.info("🗄️  Cleaning dataplane_heartbeat_log table")
    if cfg.dry_run:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM dataplane_heartbeat_log WHERE created_at < %s", (cutoff,))
            stats.dataplane_heartbeat_log_deleted = cur.fetchone()[0]
        log.info(f"  🔍 [DRY-RUN] Would delete {stats.dataplane_heartbeat_log_deleted} dataplane_heartbeat_log rows")
        return

    while True:
        with conn:
            cur = conn.cursor()
            cur.execute(
                """
                DELETE FROM dataplane_heartbeat_log
                WHERE id IN (
                    SELECT id FROM dataplane_heartbeat_log
                    WHERE created_at < %s
                    LIMIT %s
                )
                """,
                (cutoff, cfg.batch_size),
            )
            deleted = cur.rowcount
            stats.dataplane_heartbeat_log_deleted += deleted
        if deleted == 0:
            break
        if cfg.batch_sleep > 0:
            time.sleep(cfg.batch_sleep)

    log.info(f"  ✅  Deleted {stats.dataplane_heartbeat_log_deleted} dataplane_heartbeat_log rows")

# ---------------------------------------------------------------------------
# Orphan MinIO scan — delete log objects older than cutoff by LastModified
# (no DB lookup needed — works even when DB records are already gone)
# ---------------------------------------------------------------------------

def cleanup_minio_orphans(s3, cfg: Config, stats: CleanupStats, cutoff: datetime) -> None:
    """
    List all objects under job-logging/ in the bucket and delete any whose
    LastModified timestamp is older than the cutoff. This catches orphaned
    objects whose DB records were already deleted in a previous run.
    """
    log.info(f"🪣  Scanning MinIO for orphaned log objects (cutoff: {cutoff.date()})…")

    prefix = "job-logging/"
    paginator = s3.get_paginator("list_objects_v2")

    to_delete: list[dict] = []
    scanned = 0
    last_log_at = time.monotonic()
    LOG_INTERVAL_SECS = 30

    for page in paginator.paginate(Bucket=cfg.log_bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            scanned += 1
            last_modified = obj["LastModified"]
            # boto3 returns timezone-aware datetime; cutoff is also tz-aware
            if last_modified < cutoff:
                to_delete.append({"Key": obj["Key"]})

        # Flush in batches of 1000 (S3 API limit)
        if len(to_delete) >= 1000:
            _flush_minio_deletes(s3, cfg, to_delete, stats)
            to_delete = []

        now = time.monotonic()
        if now - last_log_at >= LOG_INTERVAL_SECS:
            log.info(
                f"  ⏳  MinIO orphan scan: {scanned} objects scanned"
                f", {stats.minio_orphans_deleted} deleted so far…"
            )
            last_log_at = now

    # Flush remainder
    if to_delete:
        _flush_minio_deletes(s3, cfg, to_delete, stats)

    log.info(
        f"  ✅  MinIO orphan scan complete:"
        f" scanned={scanned}"
        f" deleted={stats.minio_orphans_deleted}"
        f" failed={stats.minio_orphans_failed}"
        + (" [DRY-RUN]" if cfg.dry_run else "")
    )


def _flush_minio_deletes(s3, cfg: Config, objects: list[dict], stats: CleanupStats) -> None:
    if cfg.dry_run:
        log.info(f"  🔍 [DRY-RUN] Would delete {len(objects)} orphaned MinIO objects")
        stats.minio_orphans_deleted += len(objects)
        return
    try:
        resp = s3.delete_objects(
            Bucket=cfg.log_bucket,
            Delete={"Objects": objects, "Quiet": True},
        )
        deleted = len(objects) - len(resp.get("Errors", []))
        stats.minio_orphans_deleted += deleted
        for err in resp.get("Errors", []):
            log.warning(f"  ⚠️  MinIO orphan delete error: {err['Key']} → {err['Message']}")
            stats.minio_orphans_failed += 1
    except botocore.exceptions.ClientError as e:
        log.error(f"  ❌  MinIO orphan batch delete failed: {e}")
        stats.minio_orphans_failed += len(objects)
        stats.errors.append(str(e))


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def print_summary(cfg: Config, stats: CleanupStats, duration_secs: float) -> None:
    mode = "[bold yellow]DRY-RUN[/bold yellow]" if cfg.dry_run else "[bold green]LIVE[/bold green]"

    table = Table(box=box.ROUNDED, show_header=True, header_style="bold cyan")
    table.add_column("Table / Resource", style="dim")
    table.add_column("Deleted", justify="right", style="bold")

    rows = [
        ("jobs", stats.jobs_deleted),
        ("attempts", stats.attempts_deleted),
        ("sync_stats", stats.sync_stats_deleted),
        ("stream_stats", stats.stream_stats_deleted),
        ("stream_attempt_metadata", stats.stream_attempt_metadata_deleted),
        ("normalization_summaries", stats.normalization_summaries_deleted),
        ("stream_statuses", stats.stream_statuses_deleted),
        ("retry_states", stats.retry_states_deleted),
        ("connection_timeline_event", stats.connection_timeline_events_deleted),
        ("observability_jobs_stats", stats.observability_jobs_stats_deleted),
        ("observability_stream_stats", stats.observability_stream_stats_deleted),
        ("workload", stats.workloads_deleted),
        ("workload_queue", stats.workload_queue_deleted),
        ("workload_label", stats.workload_label_deleted),
        ("dataplane_heartbeat_log", stats.dataplane_heartbeat_log_deleted),
        ("MinIO log objects (DB-linked)", stats.minio_objects_deleted),
        ("MinIO orphaned objects", stats.minio_orphans_deleted),
    ]
    for name, count in rows:
        if count > 0:
            table.add_row(name, str(count))

    if stats.minio_objects_failed:
        table.add_row("[red]MinIO failures[/red]", f"[red]{stats.minio_objects_failed}[/red]")
    if stats.minio_orphans_failed:
        table.add_row("[red]MinIO orphan failures[/red]", f"[red]{stats.minio_orphans_failed}[/red]")

    console.print(
        Panel(
            table,
            title=f"🧹 Airbyte Cleanup Summary — {mode}",
            subtitle=f"retention={cfg.retention_days}d  batches={stats.batches_processed}  duration={duration_secs:.1f}s",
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
            "Set [bold]DRY_RUN=false[/bold] to perform actual cleanup."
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
            f"🚀 Airbyte Cleanup starting\n"
            f"   Mode:      [bold]{'[yellow]' + mode_label + '[/yellow]' if cfg.dry_run else '[green]' + mode_label + '[/green]'}[/bold]\n"
            f"   Retention: [bold]{cfg.retention_days} days[/bold]\n"
            f"   Batch:     [bold]{cfg.batch_size}[/bold] records (sleep {cfg.batch_sleep}s between batches)\n"
            f"   DB:        [bold]{cfg.db_host}:{cfg.db_port}/{cfg.db_name}[/bold]\n"
            f"   MinIO:     [bold]{cfg.minio_endpoint}[/bold] bucket=[bold]{cfg.log_bucket}[/bold]",
            border_style="blue",
        )
    )

    cutoff = datetime.now(timezone.utc) - timedelta(days=cfg.retention_days)
    log.info(f"🕐  Cutoff date: {cutoff.isoformat()}")

    # Connect to PostgreSQL
    log.info("🔌  Connecting to PostgreSQL…")
    try:
        conn = get_db_connection(cfg)
    except Exception as e:
        log.error(f"❌  PostgreSQL connection failed: {e}")
        sys.exit(1)
    log.info("  ✅  Connected to PostgreSQL")

    # Connect to MinIO
    log.info("🔌  Connecting to MinIO…")
    try:
        s3 = get_s3_client(cfg)
        s3.head_bucket(Bucket=cfg.log_bucket)
    except Exception as e:
        log.error(f"❌  MinIO connection / bucket check failed: {e}")
        conn.close()
        sys.exit(1)
    log.info(f"  ✅  MinIO bucket [bold]{cfg.log_bucket}[/bold] reachable")

    try:
        # Run timeline cleanup FIRST — removes old events by date so the UI
        # never shows events that reference jobs we are about to delete.
        # cleanup_jobs() also deletes timeline events linked to each job batch
        # (step 4b), covering events within the retention window that still
        # reference an out-of-retention job.
        cleanup_connection_timeline_events(conn, cfg, stats, cutoff)
        cleanup_jobs(conn, s3, cfg, stats, cutoff)
        cleanup_workloads(conn, cfg, stats, cutoff)
        cleanup_dataplane_heartbeats(conn, cfg, stats, cutoff)
        cleanup_minio_orphans(s3, cfg, stats, cutoff)
    except Exception as e:
        log.exception(f"❌  Unexpected error during cleanup: {e}")
        stats.errors.append(str(e))
    finally:
        conn.close()

    duration = time.monotonic() - started_at
    print_summary(cfg, stats, duration)

    if stats.errors:
        sys.exit(1)


if __name__ == "__main__":
    main()

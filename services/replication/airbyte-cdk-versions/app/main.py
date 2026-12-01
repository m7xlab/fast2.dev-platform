"""fast2dev temporary replacement for Airbyte's DeclarativeSourcesUpdater.

Runs as a sidecar of the Airbyte cron pod and reads the same database settings. Remove it and
turn ``cron.jobs.declarativeSourcesUpdater`` back on once airbytehq/airbyte#84928 is fixed.
"""
from __future__ import annotations

import logging
import os
import signal
import sys
import threading
from dataclasses import dataclass

import psycopg2

from app import updater

TAG = "fast2dev temporary replacement for Airbyte DeclarativeSourcesUpdater (airbytehq/airbyte#84928):"
logger = logging.getLogger("fast2dev.cdk_versions")


def _flag(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def _number(env: dict, name: str, default: float, low: float, high: float) -> float:
    raw = env.get(name)
    if raw in (None, ""):
        return default
    value = float(raw)
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low:g} and {high:g}")
    return value


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str
    db_sslmode: str
    airbyte_version: str | None
    interval_hours: float
    first_run_delay_seconds: float
    retry_minutes: float
    dry_run: bool
    run_once: bool
    dockerhub_username: str | None
    dockerhub_token: str | None
    log_level: str

    @classmethod
    def from_env(cls, env: dict | None = None) -> "Settings":
        env = dict(os.environ if env is None else env)
        missing = [k for k in ("DATABASE_HOST", "DATABASE_DB", "DATABASE_USER", "DATABASE_PASSWORD") if not env.get(k)]
        if missing:
            raise ValueError("missing environment: " + ", ".join(missing))
        return cls(
            db_host=env["DATABASE_HOST"],
            db_port=int(env.get("DATABASE_PORT") or 5432),
            db_name=env["DATABASE_DB"],
            db_user=env["DATABASE_USER"],
            db_password=env["DATABASE_PASSWORD"],
            db_sslmode=env.get("DATABASE_SSLMODE") or "prefer",
            airbyte_version=(env.get("AIRBYTE_VERSION") or "").strip() or None,
            interval_hours=_number(env, "INTERVAL_HOURS", 24, 0.25, 24 * 30),
            first_run_delay_seconds=_number(env, "FIRST_RUN_DELAY_SECONDS", 60, 0, 3600),
            retry_minutes=_number(env, "RETRY_MINUTES", 60, 1, 24 * 60),
            dry_run=_flag(env.get("DRY_RUN")),
            run_once=_flag(env.get("RUN_ONCE")),
            dockerhub_username=env.get("DOCKERHUB_USERNAME") or None,
            dockerhub_token=env.get("DOCKERHUB_TOKEN") or None,
            log_level=(env.get("LOG_LEVEL") or "INFO").upper(),
        )

    def connect(self):
        conn = psycopg2.connect(host=self.db_host, port=self.db_port, dbname=self.db_name, user=self.db_user,
                                password=self.db_password, sslmode=self.db_sslmode, connect_timeout=10,
                                application_name="fast2dev-airbyte-cdk-versions")
        conn.autocommit = False
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = 60000")
        conn.commit()
        return conn


def run_once(settings: Settings, fetch: updater.Fetch | None = None, connect=None) -> int:
    """One check. Returns the number of major versions written (or that would be written)."""
    if fetch is None:
        token = None
        if settings.dockerhub_username and settings.dockerhub_token:
            token = updater.docker_hub_token(settings.dockerhub_username, settings.dockerhub_token)
        fetch = updater.http_fetcher(token)
    latest = updater.latest_per_major(fetch)
    if not latest:
        raise RuntimeError(f"Docker Hub returned no version tags for {updater.REPOSITORY}")
    matrix = updater.compatibility_matrix(fetch)
    conn = (connect or settings.connect)()
    try:
        current = updater.read_current(conn)
        changes = updater.plan(current, latest, matrix, settings.airbyte_version)
        logger.info("%s airbyte=%s current=%s latest=%s changes=%d%s", TAG, settings.airbyte_version,
                    {m: v.version for m, v in sorted(current.items())},
                    {m: v.version for m, v in sorted(latest.items())}, len(changes),
                    " (dry run, nothing written)" if settings.dry_run else "")
        for new, old in changes:
            moved = updater.apply(conn, new, old, settings.dry_run)
            logger.info("%s %s major %d: %s -> %s, %d Connector Builder source version(s) %s", TAG,
                        "would set" if settings.dry_run else "set", new.major, old.version if old else "none",
                        new.version, moved, "to move" if settings.dry_run else "moved")
        return len(changes)
    finally:
        conn.close()


def main() -> int:
    try:
        settings = Settings.from_env()
    except ValueError as exc:
        logging.basicConfig(level=logging.INFO)
        logger.error("%s invalid configuration: %s", TAG, exc)
        return 2
    logging.basicConfig(level=getattr(logging, settings.log_level, logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    logger.info("%s started; checks every %gh (first in %gs, retry after a failure in %gm), dry_run=%s, "
                "docker_hub_login=%s. Remove this sidecar and enable cron.jobs.declarativeSourcesUpdater "
                "once Airbyte fixes the issue.", TAG, settings.interval_hours, settings.first_run_delay_seconds,
                settings.retry_minutes, settings.dry_run, bool(settings.dockerhub_username and settings.dockerhub_token))
    wait, failed = settings.first_run_delay_seconds, False
    while not stop.wait(wait):
        try:
            run_once(settings)
            wait, failed = settings.interval_hours * 3600, False
        except Exception as exc:  # noqa: BLE001 - keep running; the next try comes after retry_minutes
            logger.error("%s check failed: %s: %s", TAG, exc.__class__.__name__, str(exc)[:300])
            wait, failed = settings.retry_minutes * 60, True
        if settings.run_once:
            break
    logger.info("%s stopped", TAG)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

"""Fast2.Dev data orchestration health check DAG.

Purpose: detect silent failures in the airflow control plane (api-server,
metadata DB, Celery broker, scheduler heartbeat, broken DAG imports) faster
than waiting for a downstream task to fail. Runs every 15 minutes; raises on
any individual check failure.

Description: each @task probes one component of the airflow deployment and
returns a structured result. A final aggregate task logs the per-check status
and raises if any check did not pass, so a single DAG run failure surfaces the
exact failing component in the Airflow UI, task logs, and downstream alerting.

Airflow 3 version (TaskFlow API, SQLAlchemy 2.x, fabric-style @dag decorator).
Uses BaseHook + ad-hoc SQLAlchemy engines for DB access -- direct ORM access
(airflow.settings.Session, airflow.models.*) is forbidden in Airflow 3 tasks.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from airflow.sdk import dag, task
from airflow.sdk.bases.hook import BaseHook
from sqlalchemy import create_engine, text


API_SERVER_HEALTH_URL = "http://data-orchestration-api-server:8080/api/v2/monitor/health"
AIRFLOW_DB_CONN_ID = "airflow_db"
HEARTBEAT_STALE_AFTER = timedelta(minutes=5)
HTTP_TIMEOUT_SECONDS = 5
CELERY_BROKER_TIMEOUT_SECONDS = 5


def _metadata_engine():
    """Build a SQLAlchemy engine against the airflow metadata DB via BaseHook.

    Rewrites the legacy ``postgres://`` URI scheme to ``postgresql://`` -- SQLAlchemy
    2.x rejects the postgres:// prefix even though psycopg2 accepts it.
    """
    conn = BaseHook.get_connection(AIRFLOW_DB_CONN_ID)
    uri = conn.get_uri().replace("postgres://", "postgresql://", 1)
    return create_engine(uri)


@dag(
    dag_id="fast2dev_health_check",
    schedule="*/15 * * * *",
    catchup=False,
    tags=["fast2dev", "healthcheck"],
    default_args={
        "owner": "fast2dev",
        "retries": 2,
        "retry_delay": timedelta(minutes=2),
    },
)
def fast2dev_health_check():

    @task
    def check_api_server() -> dict:
        """Hit the api-server liveness endpoint."""
        import urllib.request
        try:
            with urllib.request.urlopen(API_SERVER_HEALTH_URL, timeout=HTTP_TIMEOUT_SECONDS) as resp:
                body = resp.read().decode().strip()
        except Exception as exc:
            raise RuntimeError(f"api-server unreachable: {exc}") from exc
        return {"component": "api-server", "status": "ok", "detail": body}

    @task
    def check_metadata_db() -> dict:
        """SELECT 1 against the airflow metadata DB via a Hook-derived engine."""
        with _metadata_engine().connect() as ses:
            one = ses.execute(text("SELECT 1")).scalar()
        if one != 1:
            raise RuntimeError(f"unexpected SELECT 1 result: {one!r}")
        return {"component": "metadata-db", "status": "ok"}

    @task
    def check_celery_broker() -> dict:
        """PING the Celery broker (Redis) and confirm at least one worker is registered."""
        import redis
        broker_url = os.environ.get("AIRFLOW__CELERY__BROKER_URL")
        if not broker_url:
            raise RuntimeError("AIRFLOW__CELERY__BROKER_URL is not set in env")
        client = redis.from_url(broker_url, socket_timeout=CELERY_BROKER_TIMEOUT_SECONDS)
        try:
            if not client.ping():
                raise RuntimeError("redis PING returned falsy")
            # Celery creates a static `_kombu.binding.celery.pidbox` binding on every
            # worker connect. Its existence proves at least one worker is alive and
            # subscribed to the celery control mailbox.
            if not client.exists("_kombu.binding.celery.pidbox"):
                raise RuntimeError("celery.pidbox binding missing -- no workers connected")
            bindings = client.keys("_kombu.binding.celery*")
        finally:
            client.close()
        return {
            "component": "celery-broker",
            "status": "ok",
            "detail": f"{len(bindings)} celery binding(s) present",
        }

    @task
    def check_dag_parse_errors() -> dict:
        """Count DAGs in import-error state via direct SQL on the metadata DB."""
        with _metadata_engine().connect() as ses:
            broken = ses.execute(
                text("SELECT COUNT(*) FROM dag WHERE has_import_errors = :t"),
                {"t": True},
            ).scalar()
        if broken:
            raise RuntimeError(f"{broken} DAG(s) have import errors")
        return {"component": "dag-parse", "status": "ok", "detail": "no broken DAGs"}

    @task
    def check_scheduler_heartbeat() -> dict:
        """Verify the scheduler has heartbeated recently via the job table."""
        with _metadata_engine().connect() as ses:
            row = ses.execute(
                text(
                    "SELECT latest_heartbeat FROM job "
                    "WHERE job_type = 'SchedulerJob' "
                    "ORDER BY latest_heartbeat DESC LIMIT 1"
                )
            ).first()
        if row is None or row[0] is None:
            raise RuntimeError("no scheduler heartbeat row found")
        last = row[0]
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        age = datetime.now(timezone.utc) - last
        if age > HEARTBEAT_STALE_AFTER:
            raise RuntimeError(f"scheduler heartbeat stale: {age.total_seconds():.0f}s ago")
        return {
            "component": "scheduler-heartbeat",
            "status": "ok",
            "detail": f"{age.total_seconds():.0f}s ago",
        }

    @task(trigger_rule="all_done")
    def summarize(results: list[dict]) -> None:
        """Print one line per check; raise if any check did not pass."""
        for payload in results:
            print(f"[healthcheck] {payload}")
        failed = [r for r in results if not isinstance(r, dict) or r.get("status") != "ok"]
        if failed:
            raise RuntimeError(f"healthcheck failures: {failed}")

    api = check_api_server()
    db = check_metadata_db()
    broker = check_celery_broker()
    parse = check_dag_parse_errors()
    scheduler = check_scheduler_heartbeat()

    summarize(results=[api, db, broker, parse, scheduler])


dag = fast2dev_health_check()
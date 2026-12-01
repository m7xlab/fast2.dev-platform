"""Airflow REST client.

Airflow 3 (``/api/v2``, JWT from ``POST /auth/token``) is the default; Airflow 2
(``/api/v1`` + basic auth) is used when the token endpoint does not exist or
``AIRFLOW_API_VERSION=v1`` is set.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

import requests

from ..util import CIError, info, require_env, warn

TERMINAL_STATES = {"success", "failed", "upstream_failed"}
# DagRun / TI states that mean workers may still Variable.get / re-parse the DAG file.
ACTIVE_RUN_STATES = {"queued", "running", "scheduled", "restarting"}
ACTIVE_TI_STATES = {
    "queued",
    "running",
    "scheduled",
    "restarting",
    "up_for_retry",
    "up_for_reschedule",
    "deferred",
}


class Airflow:
    def __init__(self, url: str | None = None, user: str | None = None, password: str | None = None, timeout: int = 30):
        if url is None:
            env = require_env("AIRFLOW_URL", "AIRFLOW_USER", "AIRFLOW_PASSWORD")
            url, user, password = env["AIRFLOW_URL"], env["AIRFLOW_USER"], env["AIRFLOW_PASSWORD"]
        self.url = url.rstrip("/")
        self.user = user or ""
        self.password = password or ""
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers["Content-Type"] = "application/json"
        self.version = os.environ.get("AIRFLOW_API_VERSION", "").lower() or self._negotiate()

    def _negotiate(self) -> str:
        last_exc: BaseException | None = None
        for attempt in range(1, 9):
            try:
                resp = self.session.post(
                    f"{self.url}/auth/token",
                    json={"username": self.user, "password": self.password},
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:
                last_exc = exc
                warn(f"Airflow auth unreachable (attempt {attempt}/8): {exc}")
                time.sleep(5 * attempt)
                continue
            if resp.status_code in (200, 201):
                self.session.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"
                return "v2"
            if resp.status_code in (404, 405):
                self.session.auth = (self.user, self.password)
                return "v1"
            raise CIError(f"Airflow authentication failed ({resp.status_code}): {resp.text[:200]}")
        raise CIError(f"Airflow is unreachable at {self.url}: {last_exc}") from last_exc

    def _request(self, method: str, path: str, *, ok=(200,), allow=(), retries: int = 3, **kwargs) -> requests.Response:
        url = f"{self.url}/api/{self.version}{path}"
        for attempt in range(1, retries + 1):
            try:
                resp = self.session.request(method, url, timeout=self.timeout, **kwargs)
            except requests.RequestException as exc:
                if attempt == retries:
                    raise CIError(f"{method} {path} failed: {exc}") from exc
                time.sleep(3 * attempt)
                continue
            if resp.status_code in ok or resp.status_code in allow:
                return resp
            if resp.status_code >= 500 and attempt < retries:
                time.sleep(3 * attempt)
                continue
            raise CIError(f"{method} {path} returned {resp.status_code}: {resp.text[:300]}")
        raise CIError(f"{method} {path} failed")

    # ---- variables ------------------------------------------------------------

    def get_variable(self, key: str) -> dict[str, Any] | None:
        resp = self._request("GET", f"/variables/{key}", allow=(404,))
        if resp.status_code == 404:
            return None
        value = resp.json().get("value")
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return None

    def upsert_variable(self, key: str, value: dict[str, Any]) -> None:
        body = {"key": key, "value": json.dumps(value)}
        resp = self._request("PATCH", f"/variables/{key}", json=body, allow=(404,))
        if resp.status_code == 404:
            self._request("POST", "/variables", json=body, ok=(200, 201))
        # Read-after-write: "saved" must mean the DAG runners' Airflow can GET it.
        if self.get_variable(key) is None:
            raise CIError(f"airflow variable {key} save reported ok but GET returned 404 at {self.url}")
        info(f"airflow variable {key} saved")

    def delete_variable(self, key: str) -> None:
        self._request("DELETE", f"/variables/{key}", ok=(200, 204), allow=(404,))
        info(f"airflow variable {key} deleted")

    # ---- DAGs ----------------------------------------------------------------

    def _find_dag(self, dag_id: str) -> dict[str, Any] | None:
        """Resolve a DAG via GET /dags/{id}, then AF 3.2 list (`dag_id_pattern`) if GET is 404."""
        resp = self._request("GET", f"/dags/{dag_id}", allow=(404,))
        if resp.status_code == 200:
            return resp.json()
        listed = self._request(
            "GET",
            "/dags",
            allow=(400, 404, 422),
            params={"dag_id_pattern": dag_id, "limit": 100},
        )
        if listed.status_code != 200:
            return None
        for dag in listed.json().get("dags") or []:
            if dag.get("dag_id") == dag_id:
                return dag
        return None

    def wait_for_dag(self, dag_id: str, timeout: int = 1800, interval: int = 5) -> None:
        """Wait until the DAG processor has picked up the DAG from the git-synced repo."""
        deadline = time.time() + timeout
        last_note = ""
        while True:
            body = self._find_dag(dag_id)
            if body and not body.get("has_import_errors"):
                info(f"DAG {dag_id} is registered in Airflow")
                return
            if body and body.get("has_import_errors"):
                note = f"DAG {dag_id} has import errors"
            else:
                note = f"waiting for DAG {dag_id} to appear in Airflow"
            if note != last_note:
                info(note)
                last_note = note
            if time.time() > deadline:
                raise CIError(f"DAG {dag_id} did not appear in Airflow within {timeout}s (check DAG import errors)")
            time.sleep(interval)

    def unpause(self, dag_id: str) -> None:
        self._request("PATCH", f"/dags/{dag_id}", json={"is_paused": False})

    def pause(self, dag_id: str) -> None:
        """Pause a DAG; 404 is fine (already torn down or never registered)."""
        self._request("PATCH", f"/dags/{dag_id}", json={"is_paused": True}, allow=(404,))

    def _dag_runs(self, dag_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        resp = self._request(
            "GET",
            f"/dags/{dag_id}/dagRuns",
            allow=(404,),
            params={"limit": limit, "order_by": "-start_date"},
        )
        if resp.status_code == 404:
            return []
        body = resp.json()
        runs = body.get("dag_runs") or []
        return runs if isinstance(runs, list) else []

    def active_runs(self, dag_id: str) -> list[dict[str, Any]]:
        """Return DagRuns that are still queued/running."""
        return [r for r in self._dag_runs(dag_id) if str(r.get("state", "")).lower() in ACTIVE_RUN_STATES]

    def active_task_instances(self, dag_id: str) -> list[dict[str, Any]]:
        """TIs still executing even if the DagRun already flipped to failed/success.

        Airflow can mark a DagRun terminal (e.g. ``check_all_tasks_status`` failed) while
        sibling tasks are ``up_for_retry`` / mid-schedule. Those workers re-import the DAG
        and call ``Variable.get(BASH_SECRETS_*)`` — teardown must wait for them.
        """
        active: list[dict[str, Any]] = []
        for run in self._dag_runs(dag_id, limit=5):
            run_id = run.get("dag_run_id") or run.get("run_id")
            if not run_id:
                continue
            resp = self._request(
                "GET",
                f"/dags/{dag_id}/dagRuns/{run_id}/taskInstances",
                allow=(404,),
                params={"limit": 200},
            )
            if resp.status_code == 404:
                continue
            body = resp.json()
            tis = body.get("task_instances") or []
            if not isinstance(tis, list):
                continue
            for ti in tis:
                if str(ti.get("state", "")).lower() in ACTIVE_TI_STATES:
                    active.append(ti)
        return active

    def fail_active_runs(self, dag_id: str) -> list[str]:
        """Mark queued/running DagRuns failed (left over by a superseded pipeline run)."""
        stopped: list[str] = []
        for run in self.active_runs(dag_id):
            run_id = run.get("dag_run_id") or run.get("run_id")
            if not run_id:
                continue
            self._request(
                "PATCH",
                f"/dags/{dag_id}/dagRuns/{run_id}",
                json={"state": "failed"},
                allow=(404, 409),
            )
            stopped.append(str(run_id))
        return stopped

    def failed_tasks(self, dag_id: str, run_id: str) -> list[dict[str, Any]]:
        """Failed / upstream_failed task instances of one DagRun (best effort)."""
        try:
            resp = self._request(
                "GET",
                f"/dags/{dag_id}/dagRuns/{run_id}/taskInstances",
                allow=(404,),
                params={"limit": 1000},
            )
        except Exception:  # noqa: BLE001
            return []
        if resp.status_code == 404:
            return []
        tis = resp.json().get("task_instances") or []
        return [t for t in tis if str(t.get("state", "")).lower() in ("failed", "upstream_failed")]

    def wait_until_idle(self, dag_id: str, timeout: int = 600, interval: int = 10) -> None:
        """Block until no active DagRuns/TIs remain so teardown can safely delete variables.

        e2e-run's wait_for_run can return on a terminal DagRun while workers still re-parse
        the DAG (Variable.get at import time). Deleting BASH_SECRETS_* in that window
        causes VARIABLE_NOT_FOUND mid-retry (seen on e2e_c6fa919_*).
        """
        deadline = time.time() + timeout
        last_note = ""
        while True:
            try:
                runs = self.active_runs(dag_id)
                tis = self.active_task_instances(dag_id)
            except CIError as exc:
                warn(f"transient Airflow API error while waiting for {dag_id} idle: {exc}")
                runs, tis = [{"dag_run_id": "?"}], []
            if not runs and not tis:
                info(f"DAG {dag_id} is idle — safe to tear down secrets")
                return
            bits = []
            if runs:
                ids = ", ".join(str(r.get("dag_run_id") or r.get("run_id") or "?") for r in runs[:5])
                bits.append(f"{len(runs)} run(s): {ids}")
            if tis:
                bits.append(f"{len(tis)} active task(s)")
            note = f"waiting for {dag_id} to go idle ({'; '.join(bits)})"
            if note != last_note:
                info(note)
                last_note = note
            if time.time() > deadline:
                warn(f"DAG {dag_id} still busy after {timeout}s — proceeding with teardown")
                return
            time.sleep(interval)

    def trigger(self, dag_id: str, run_id: str) -> None:
        body: dict[str, Any] = {"dag_run_id": run_id}
        if self.version == "v2":
            body["logical_date"] = None
        for attempt in range(1, 13):
            resp = self._request("POST", f"/dags/{dag_id}/dagRuns", json=body, allow=(409, 404), retries=6)
            if resp.status_code == 404:
                warn(f"DAG {dag_id} not triggerable yet (attempt {attempt}/12)")
                time.sleep(10)
                continue
            info(f"DAG {dag_id} run {run_id} " + ("already exists" if resp.status_code == 409 else "triggered"))
            return
        raise CIError(f"DAG {dag_id} was registered but could not be triggered (404 on dagRuns)")

    def run_state(self, dag_id: str, run_id: str) -> str:
        return self._request("GET", f"/dags/{dag_id}/dagRuns/{run_id}", retries=8).json().get("state", "")

    def wait_for_run(self, dag_id: str, run_id: str, timeout: int, interval: int = 30) -> str:
        deadline = time.time() + timeout
        state = ""
        while time.time() < deadline:
            try:
                state = self.run_state(dag_id, run_id)
            except CIError as exc:
                warn(f"transient Airflow API error while polling {dag_id} {run_id}: {exc}")
                time.sleep(min(interval, 15))
                continue
            if state in TERMINAL_STATES:
                return state
            time.sleep(interval)
        warn(f"DAG {dag_id} run {run_id} still {state or 'unknown'} after {timeout}s")
        return state or "timeout"

    def delete_dag(self, dag_id: str) -> None:
        self._request("DELETE", f"/dags/{dag_id}", ok=(200, 204), allow=(404, 409))
        info(f"DAG {dag_id} deleted from Airflow metadata")

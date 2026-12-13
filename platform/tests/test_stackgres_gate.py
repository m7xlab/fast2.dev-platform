"""The StackGres gate ignores failures of managed-SQL script entries that were removed later."""
import pytest

from cli import service_gates as gates

CLUSTER = {
    "spec": {"managedSql": {"scripts": [{"id": 0, "sgScript": "fast2dev-global-psql-default"},
                                         {"id": 1, "sgScript": "database-init-script"}]}},
    "status": {"managedSql": {"scripts": [
        {"id": 0, "completedAt": "2026-12-10T23:41:40Z", "scripts": [{"id": 0, "version": 0}]},
        {"id": 1, "completedAt": "2026-12-10T22:15:52Z", "failedAt": "2026-12-10T23:27:32Z",
         "scripts": [{"id": 0, "version": 0},
                     {"id": 1, "version": 0, "failure": 'ERROR: database "keycloak" already exists'}]},
    ]}},
}


def _patch(monkeypatch, init_script_ids):
    scripts = {"fast2dev-global-psql-default": [{"id": 0, "version": 0}],
               "database-init-script": [{"id": i, "version": 0} for i in init_script_ids]}

    def get_json(args, kc):
        if args[1] == "sgcluster":
            return CLUSTER
        if args[1] == "sgscript":
            return {"spec": {"scripts": scripts[args[2]]}}
        return None

    monkeypatch.setattr(gates.r, "get_json", get_json)
    monkeypatch.setattr(gates.r, "wait_job_complete", lambda *a, **k: None)

    def wait_until(check, timeout, what, log):
        ok, _ = check()
        assert ok
    monkeypatch.setattr(gates.r, "wait_until", wait_until)


def test_failure_of_a_removed_script_entry_is_ignored(monkeypatch):
    _patch(monkeypatch, [0])
    gates._gate_stackgres("5.0_stackgres_postgresql", "global-postgresql", "kc", print)


def test_failure_of_a_current_script_entry_fails_the_gate(monkeypatch):
    _patch(monkeypatch, [0, 1])
    with pytest.raises(gates.r.GateError, match="keycloak"):
        gates._gate_stackgres("5.0_stackgres_postgresql", "global-postgresql", "kc", print)


def test_unreadable_sgscript_keeps_every_failure(monkeypatch):
    _patch(monkeypatch, [0])
    real = gates.r.get_json
    monkeypatch.setattr(gates.r, "get_json", lambda args, kc: None if args[1] == "sgscript" else real(args, kc))
    with pytest.raises(gates.r.GateError, match="keycloak"):
        gates._gate_stackgres("5.0_stackgres_postgresql", "global-postgresql", "kc", print)


def test_data_replication_waits_for_the_destination_job(monkeypatch):
    waited = []
    monkeypatch.setattr(gates.r, "wait_job_complete", lambda ns, job, kc, t, log: waited.append((ns, job)))
    gates.SPECIFIC_GATES["4.0_data_replication"](None, "data-replication", "kc", print)
    assert waited == [("data-replication", "airbyte-db-schema-restore-job")]


def test_a_failed_destination_job_fails_the_gate(monkeypatch):
    def failing(ns, job, kc, t, log):
        raise gates.r.GateError(f"job {job} failed: BackoffLimitExceeded")
    monkeypatch.setattr(gates.r, "wait_job_complete", failing)
    with pytest.raises(gates.r.GateError, match="airbyte-db-schema-restore-job"):
        gates.SPECIFIC_GATES["4.0_data_replication"](None, "data-replication", "kc", print)

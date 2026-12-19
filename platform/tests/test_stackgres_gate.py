"""The StackGres gate ignores failures of removed script entries and of databases that already exist."""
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


def _rerun_cluster(failure_code):
    return {
        "spec": CLUSTER["spec"],
        "status": {"managedSql": {"scripts": [
            CLUSTER["status"]["managedSql"]["scripts"][0],
            {"id": 1, "completedAt": "2026-12-10T22:15:52Z", "failedAt": "2026-12-18T12:00:43Z",
             "scripts": [{"id": 0, "version": 4, "failureCode": failure_code,
                          "failure": 'ERROR: database "keycloak" already exists'},
                         {"id": 1, "version": 4}]},
        ]}},
    }


@pytest.mark.parametrize("code, passes", [("42P04", True), ("42501", False)])
def test_existing_database_on_a_rerun_passes_the_gate(monkeypatch, code, passes):
    _patch(monkeypatch, [0, 1])
    cluster = _rerun_cluster(code)
    scripts = {"fast2dev-global-psql-default": [{"id": 0, "version": 0}],
               "database-init-script": [{"id": 0, "version": 4}, {"id": 1, "version": 4}]}
    monkeypatch.setattr(gates.r, "get_json", lambda args, kc: cluster if args[1] == "sgcluster"
                        else {"spec": {"scripts": scripts[args[2]]}} if args[1] == "sgscript" else None)
    monkeypatch.setattr(gates.r, "items", lambda *a, **k: [])
    if passes:
        gates._gate_stackgres("5.0_stackgres_postgresql", "global-postgresql", "kc", print)
    else:
        with pytest.raises(gates.r.GateError, match="keycloak"):
            gates._gate_stackgres("5.0_stackgres_postgresql", "global-postgresql", "kc", print)


def test_failed_run_without_failure_details_is_not_done(monkeypatch):
    cluster = {
        "spec": CLUSTER["spec"],
        "status": {"managedSql": {"scripts": [
            CLUSTER["status"]["managedSql"]["scripts"][0],
            {"id": 1, "failedAt": "2026-12-18T12:00:43Z", "scripts": []},
        ]}},
    }
    monkeypatch.setattr(gates.r, "get_json", lambda args, kc: cluster if args[1] == "sgcluster"
                        else {"spec": {"scripts": [{"id": 0, "version": 0}]}} if args[1] == "sgscript" else None)
    monkeypatch.setattr(gates.r, "wait_job_complete", lambda *a, **k: None)
    results = []
    monkeypatch.setattr(gates.r, "wait_until", lambda check, *a: results.append(check()))
    monkeypatch.setattr(gates.r, "items", lambda *a, **k: [])
    gates._gate_stackgres("5.0_stackgres_postgresql", "global-postgresql", "kc", print)
    assert results[0][0] is False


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

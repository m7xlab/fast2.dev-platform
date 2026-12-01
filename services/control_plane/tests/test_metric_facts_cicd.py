import asyncio
import logging
import random
import re
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy.dialects.postgresql import asyncpg

import reference_metrics
from app.models.metric_facts import CicdWorkflowFact
from app.services import platform_metrics
from app.services.metric_facts import cicd_sync, store
from metric_facts_db import facts  # noqa: F401

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
TS = "%Y-%m-%dT%H:%M:%SZ"
STAMP = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"
SELECTOR = re.compile(rf"spec\.startedAt>({STAMP})(?:,spec\.startedAt<({STAMP}))?")
LIVE_PATH = "/apis/argoproj.io/v1alpha1/namespaces/data-cicd-workflows/workflows"

FROZEN_FAMILIES = [
    ("fast2dev_cicd_runs", "CI/CD workflow runs per template, phase and day (last 35 days).",
     ["template", "phase", "day"]),
    ("fast2dev_cicd_run_duration_seconds",
     "Run time of finished CI/CD workflows per template and local start day (last 35 days).",
     ["template", "day", "stat"]),
    ("fast2dev_cicd_period_runs",
     "CI/CD runs started from local midnight to the same time of day, today and 1, 7, 14 days back.",
     ["template", "phase", "period"]),
    ("fast2dev_cicd_period_run_seconds",
     "Run time of CI/CD runs that started and finished inside the period window.", ["template", "period"]),
    ("fast2dev_cicd_active", "CI/CD workflows running or waiting now.", ["phase"]),
    ("fast2dev_cicd_last_run_timestamp_seconds", "Start time of the latest run per template.",
     ["template", "phase"]),
]


def wf(uid, phase, started, finished=None, template="f2d-dbt-pr", ref=None):
    labels = {"workflows.argoproj.io/workflow-template": template} if template else {}
    spec = {"workflowTemplateRef": {"name": ref}} if ref else {}
    status = {"phase": phase, "startedAt": started.strftime(TS) if started else None,
              "finishedAt": finished.strftime(TS) if finished else None}
    return {"metadata": {"uid": uid, "name": f"wf-{uid}", "labels": labels}, "spec": spec, "status": status}


def _stamp(value):
    return datetime.strptime(value, TS).replace(tzinfo=timezone.utc)


class FakeCluster:
    """The Kubernetes Workflow list and the Argo archive behind one httpx transport."""

    def __init__(self, db, clock) -> None:
        self.db, self.clock = db, clock
        self.live: dict[str, dict] = {}
        self.archive: dict[str, dict] = {}
        self.requests: list[tuple[str, dict]] = []
        self.live_status = 200
        self.archive_status = 200
        self.call_seconds = 0.0

    def calls(self, kind):
        return [params for k, params in self.requests if k == kind]

    def selectors(self):
        return [params["listOptions.fieldSelector"] for params in self.calls("archive")
                if "listOptions.continue" not in params]

    def _page(self, items, params, limit_key, continue_key):
        offset, limit = int(params.get(continue_key) or 0), int(params[limit_key])
        following = str(offset + limit) if offset + limit < len(items) else ""
        return httpx.Response(200, json={"items": items[offset:offset + limit], "metadata": {"continue": following}})

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert self.db.open_sessions == 0, "a database session is open during an API call"
        assert request.headers["Authorization"] == "Bearer t"
        self.clock.t += self.call_seconds
        params = dict(request.url.params)
        if request.url.path == "/api/v1/archived-workflows":
            self.requests.append(("archive", params))
            assert params["namespace"] == "data-cicd-workflows" and params["listOptions.limit"] == "200"
            if self.archive_status != 200:
                return httpx.Response(self.archive_status)
            match = SELECTOR.fullmatch(params["listOptions.fieldSelector"])
            assert match, params["listOptions.fieldSelector"]
            lower, upper = _stamp(match.group(1)), _stamp(match.group(2)) if match.group(2) else None
            items = [w for w in self.archive.values()
                     if lower < _stamp(w["status"]["startedAt"]) and (upper is None or _stamp(w["status"]["startedAt"]) < upper)]
            return self._page(items, params, "listOptions.limit", "listOptions.continue")
        assert request.url.path == LIVE_PATH, request.url.path
        self.requests.append(("live", params))
        if self.live_status != 200:
            return httpx.Response(self.live_status)
        return self._page(list(self.live.values()), params, "limit", "continue")


class Cicd:
    def __init__(self, facts, cluster) -> None:
        self.facts, self.db, self.cluster, self.clock = facts, facts.db, cluster, facts.clock

    def sync(self, now):
        return asyncio.run(cicd_sync.sync(now))

    def metrics(self, now, archive_on=True):
        return self.db.run(store.cicd_metrics, now, platform_metrics._tz(), archive_on)

    def samples(self, now):
        result = self.sync(now)
        families = dict(self.metrics(now).families)
        families["active"] = result.active
        return {name: rows for name, _doc, _labels, rows in platform_metrics._cicd_samples(families)}

    def rows(self):
        return {r["uid"]: r for r in self.db.rows(CicdWorkflowFact)}

    def history_loaded(self, now):
        self.db.run(lambda s: store.save_state(s, cicd_sync.HISTORY, initial_done=True, last_success_at=now))

    def collect(self):
        return {name: rows for name, _, _, rows in asyncio.run(platform_metrics._collect_cicd())}


@pytest.fixture
def cicd(facts, monkeypatch, tmp_path):  # noqa: F811
    from app.config import settings

    (tmp_path / "token").write_text("t\n")
    cluster = FakeCluster(facts.db, facts.clock)
    monkeypatch.setattr(cicd_sync, "SA_DIR", str(tmp_path))
    monkeypatch.setattr(cicd_sync, "time", facts.clock)
    monkeypatch.setattr(cicd_sync, "_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(cluster.handler)))
    monkeypatch.setattr(settings, "argo_server_url", "http://argo:2746/")
    monkeypatch.setattr(settings, "cicd_namespace", "data-cicd-workflows")
    monkeypatch.setattr(settings, "metrics_timezone", "UTC")
    monkeypatch.setattr(platform_metrics, "_hurry", set())
    return Cicd(facts, cluster)


def _by_phase(samples):
    out = {}
    for labels, n in samples["fast2dev_cicd_runs"]:
        out[labels[1]] = out.get(labels[1], 0) + n
    return out


def test_live_request_selects_workflows_that_are_not_archived(cicd):
    cicd.sync(NOW)
    live = cicd.cluster.calls("live")
    assert live == [{"labelSelector": "workflows.argoproj.io/workflow-archiving-status!=Archived", "limit": "200"}]


def test_archived_and_live_copy_of_a_run_is_one_row_and_the_live_phase_wins(cicd):
    c = cicd.cluster
    start = NOW - timedelta(minutes=5)
    cicd.history_loaded(NOW)
    for uid, phase in (("a", "Succeeded"), ("b", "Succeeded"), ("c", "Succeeded")):
        c.archive[uid] = wf(uid, phase, start, start + timedelta(minutes=1))
    c.live["c"] = wf("c", "Failed", start, start + timedelta(minutes=1))
    c.live["d"] = wf("d", "Running", start)
    cicd.db.statements.clear()
    samples = cicd.samples(NOW)
    assert _by_phase(samples) == {"Succeeded": 2, "Failed": 1, "Running": 1}
    assert cicd.rows()["c"]["phase"] == "Failed" and len(cicd.rows()) == 4
    inserts = [n for sql, n in cicd.db.statements if sql.startswith("INSERT") and "cicd_workflow_fact (" in sql]
    assert inserts == [4 * len(CicdWorkflowFact.__table__.columns) + len(store.UNFINISHED_PHASES)]


def test_history_pass_does_not_overwrite_a_run_the_live_list_holds(cicd):
    start = NOW - timedelta(minutes=5)
    cicd.cluster.archive["c"] = wf("c", "Succeeded", start, start + timedelta(minutes=1))
    cicd.cluster.live["c"] = wf("c", "Failed", start, start + timedelta(minutes=1))
    assert cicd.sync(NOW).backlog is False
    assert cicd.rows()["c"]["phase"] == "Failed"


def test_finished_run_still_in_the_live_list_is_stored_with_its_final_phase(cicd):
    start = NOW - timedelta(minutes=30)
    cicd.cluster.live["a"] = wf("a", "Succeeded", start, start + timedelta(minutes=4))
    samples = cicd.samples(NOW)
    row = cicd.rows()["a"]
    assert (row["phase"], row["run_seconds"], row["missing_since"]) == ("Succeeded", 240.0, None)
    assert _by_phase(samples) == {"Succeeded": 1}
    assert samples["fast2dev_cicd_active"] == []
    cicd.sync(NOW + timedelta(minutes=2))
    assert cicd.rows()["a"]["missing_since"] is None


def test_run_archived_long_after_it_left_the_live_list_is_stored(cicd):
    c = cicd.cluster
    start = NOW - timedelta(minutes=10)
    c.live["a"] = wf("a", "Running", start)
    cicd.sync(NOW)
    del c.live["a"]
    for minutes in range(2, 30, 2):
        cicd.sync(NOW + timedelta(minutes=minutes))
    assert store.utc(cicd.rows()["a"]["missing_since"]) == NOW + timedelta(minutes=2)
    assert c.selectors()[-1] == f"spec.startedAt>{(start - timedelta(seconds=600)).strftime(TS)}"
    c.archive["a"] = wf("a", "Succeeded", start, start + timedelta(minutes=11))
    samples = cicd.samples(NOW + timedelta(minutes=30))
    row = cicd.rows()["a"]
    assert (row["phase"], row["missing_since"], row["run_seconds"]) == ("Succeeded", None, 660.0)
    assert _by_phase(samples) == {"Succeeded": 1}


def test_unfinished_run_gone_from_live_and_archive_is_hidden_then_deleted(cicd):
    c = cicd.cluster
    start = NOW - timedelta(minutes=10)
    c.live["a"] = wf("a", "Running", start)
    c.live["b"] = wf("b", "Pending", start)
    assert _by_phase(cicd.samples(NOW)) == {"Running": 1, "Pending": 1}
    c.live.clear()
    later = NOW + timedelta(minutes=2)
    samples = cicd.samples(later)
    assert samples["fast2dev_cicd_runs"] == [] and samples["fast2dev_cicd_last_run_timestamp_seconds"] == []
    assert set(cicd.rows()) == {"a", "b"}
    c.archive["b"] = wf("b", "Failed", start, start + timedelta(minutes=1))
    assert _by_phase(cicd.samples(NOW + timedelta(hours=1))) == {"Failed": 1}
    cicd.sync(later + timedelta(hours=24) - timedelta(seconds=1))
    assert set(cicd.rows()) == {"a", "b"}
    cicd.sync(later + timedelta(hours=24))
    assert set(cicd.rows()) == {"b"}


def test_first_start_reads_the_last_ten_minutes_then_history_newest_first(cicd):
    c = cicd.cluster
    c.archive["new"] = wf("new", "Succeeded", NOW - timedelta(hours=3), NOW - timedelta(hours=2))
    c.archive["old"] = wf("old", "Failed", NOW - timedelta(days=34, hours=20), NOW - timedelta(days=34, hours=19))
    c.archive["expired"] = wf("expired", "Failed", NOW - timedelta(days=35, seconds=1))
    c.call_seconds = 2.0
    first = cicd.sync(NOW)
    assert first.backlog is True
    selectors = c.selectors()
    assert selectors[0] == "spec.startedAt>2026-11-28T11:50:00Z"
    assert selectors[1] == "spec.startedAt>2026-11-27T11:59:59Z,spec.startedAt<2026-11-28T12:00:00Z"
    assert selectors[2] == "spec.startedAt>2026-11-26T11:59:59Z,spec.startedAt<2026-11-27T12:00:00Z"
    done = len(selectors) - 1
    assert 0 < done < 35 and cicd.db.state(cicd_sync.HISTORY).slice_index == done
    assert set(cicd.rows()) == {"new"}
    metrics = cicd.metrics(NOW)
    assert metrics.families == {} and metrics.not_ready_reason == "CI/CD run history is still loading"

    c.requests.clear()
    c.call_seconds = 0.0
    later = NOW + timedelta(seconds=5)
    assert cicd.sync(later).backlog is False
    slices = c.selectors()[1:]
    assert slices[0].endswith(f"<{(NOW - timedelta(days=done)).strftime(TS)}")
    assert slices[-1] == "spec.startedAt>2026-10-24T11:59:59Z,spec.startedAt<2026-10-25T12:00:00Z"
    assert len(slices) == 35 - done
    state = cicd.db.state(cicd_sync.HISTORY)
    assert (state.initial_done, state.last_success_at, state.pass_started_at, state.slice_index) == (
        True, later, None, None)
    assert set(cicd.rows()) == {"new", "old"}
    metrics = cicd.metrics(later)
    assert set(metrics.families) == {"runs", "run_duration_seconds", "period_runs", "period_run_seconds",
                                     "last_run_timestamp_seconds"}
    assert metrics.not_ready_reason is None and metrics.lag_reason is None

    c.requests.clear()
    cicd.sync(later + timedelta(minutes=2))
    assert len(c.selectors()) == 1


def test_every_field_selector_has_the_archive_timestamp_format(cicd):
    odd = NOW + timedelta(seconds=7, microseconds=123456)
    cicd.sync(odd)
    selectors = cicd.cluster.selectors()
    assert len(selectors) == 36
    assert re.fullmatch(rf"spec\.startedAt>{STAMP}", selectors[0])
    for selector in selectors[1:]:
        match = re.fullmatch(rf"spec\.startedAt>({STAMP}),spec\.startedAt<({STAMP})", selector)
        assert match and _stamp(match.group(2)) - _stamp(match.group(1)) == timedelta(seconds=86401)


def test_stored_running_run_pins_the_lower_bound_to_its_start(cicd):
    start = NOW - timedelta(hours=7)
    cicd.cluster.live["a"] = wf("a", "Running", start)
    cicd.sync(NOW)
    cicd.cluster.requests.clear()
    cicd.sync(NOW + timedelta(minutes=2))
    assert cicd.cluster.selectors() == [f"spec.startedAt>{(start - timedelta(seconds=600)).strftime(TS)}"]


def test_old_watermark_caps_the_lower_bound_and_requests_a_history_pass(cicd):
    c = cicd.cluster
    cicd.history_loaded(NOW - timedelta(hours=1))
    cicd.db.run(lambda s: store.save_state(s, cicd_sync.SOURCE, watermark=NOW - timedelta(hours=30)))
    c.archive_status = 500
    cicd.sync(NOW)
    assert c.selectors()[0] == f"spec.startedAt>{(NOW - timedelta(hours=24, seconds=600)).strftime(TS)}"
    assert cicd.db.state(cicd_sync.HISTORY).requested is True
    assert cicd.db.state(cicd_sync.SOURCE).watermark == NOW - timedelta(hours=30)

    c.archive_status = 200
    c.requests.clear()
    later = NOW + timedelta(minutes=2)
    cicd.sync(later)
    assert len(c.selectors()) == 36
    state = cicd.db.state(cicd_sync.HISTORY)
    assert (state.requested, state.last_success_at) == (False, later)
    assert cicd.db.state(cicd_sync.SOURCE).watermark == later


def test_stalled_history_pass_starts_again_from_the_newest_day(cicd):
    c = cicd.cluster
    c.archive_status = 500
    cicd.sync(NOW)
    assert cicd.db.state(cicd_sync.HISTORY).pass_started_at == NOW
    c.archive_status = 200
    later = NOW + timedelta(hours=25)
    c.requests.clear()
    cicd.sync(later)
    assert c.selectors()[1].endswith(f"<{later.strftime(TS)}")
    assert cicd.db.state(cicd_sync.HISTORY).initial_done is True


def test_archive_error_keeps_live_data_flowing_and_degrades_after_the_lag_limit(cicd):
    c = cicd.cluster
    now = datetime.now(timezone.utc)
    c.live["a"] = wf("a", "Running", now - timedelta(minutes=3))
    assert "fast2dev_cicd_runs" in cicd.collect()
    watermark = cicd.db.state(cicd_sync.SOURCE).watermark

    c.archive_status = 503
    c.live["b"] = wf("b", "Pending", now - timedelta(minutes=1))
    samples = cicd.collect()
    assert dict((l[0], v) for l, v in samples["fast2dev_cicd_active"]) == {"Running": 1, "Pending": 1}
    assert set(cicd.rows()) == {"a", "b"}
    assert cicd.db.state(cicd_sync.SOURCE).watermark == watermark

    cicd.db.run(lambda s: store.save_state(s, cicd_sync.SOURCE, watermark=now - timedelta(seconds=1000)))
    with pytest.raises(platform_metrics.SourceDegraded) as err:
        asyncio.run(platform_metrics._collect_cicd())
    assert err.value.reason.startswith("cicd_workflows: last completed archive read started at")
    assert [name for name, _doc, _labels, _rows in err.value.samples] == [f[0] for f in FROZEN_FAMILIES]


def test_live_read_error_publishes_stored_runs_without_active(cicd):
    now = datetime.now(timezone.utc)
    cicd.cluster.live["a"] = wf("a", "Running", now - timedelta(minutes=3))
    cicd.collect()
    cicd.cluster.live_status = 500
    with pytest.raises(platform_metrics.SourceDegraded) as err:
        asyncio.run(platform_metrics._collect_cicd())
    assert err.value.reason.startswith("sync failed: HTTPStatusError(")
    names = [name for name, _doc, _labels, _rows in err.value.samples]
    assert "fast2dev_cicd_active" not in names and "fast2dev_cicd_runs" in names


def test_loading_history_reports_down_and_asks_for_a_short_pause(cicd):
    cicd.cluster.call_seconds = 2.0
    cicd.cluster.live["a"] = wf("a", "Running", datetime.now(timezone.utc) - timedelta(minutes=3))
    with pytest.raises(platform_metrics.SourceDegraded) as err:
        asyncio.run(platform_metrics._collect_cicd())
    assert err.value.reason == "CI/CD run history is still loading"
    assert [(name, rows) for name, _doc, _labels, rows in err.value.samples] == [
        ("fast2dev_cicd_active", [(["Running"], 1)])]
    assert platform_metrics._hurry == {"cicd"}
    cicd.cluster.call_seconds = 0.0
    assert len(cicd.collect()) == 6
    assert platform_metrics._hurry == set()


@pytest.mark.parametrize("status", [403, 500, 503])
def test_archive_that_never_answers_does_not_ask_for_a_short_pause(cicd, status):
    c = cicd.cluster
    c.archive_status = status
    now = datetime.now(timezone.utc)
    c.live["a"] = wf("a", "Succeeded", now - timedelta(minutes=9), now - timedelta(minutes=5))
    for _ in range(3):
        with pytest.raises(platform_metrics.SourceDegraded) as err:
            asyncio.run(platform_metrics._collect_cicd())
        assert err.value.reason == "cicd_workflows: no completed archive read yet"
        assert platform_metrics._hurry == set()
    assert set(cicd.rows()) == {"a"}
    assert cicd.sync(now).backlog is False
    assert cicd.db.state(cicd_sync.HISTORY).initial_done is False

    c.archive_status = 200
    assert len(cicd.collect()) == 6
    assert platform_metrics._hurry == set()


def test_history_pass_that_stops_failing_mid_way_ends_the_short_pause(cicd):
    c = cicd.cluster
    c.call_seconds = 2.0
    with pytest.raises(platform_metrics.SourceDegraded):
        asyncio.run(platform_metrics._collect_cicd())
    assert platform_metrics._hurry == {"cicd"}
    c.call_seconds = 0.0
    c.archive_status = 503
    with pytest.raises(platform_metrics.SourceDegraded):
        asyncio.run(platform_metrics._collect_cicd())
    assert platform_metrics._hurry == set()


def test_failed_live_read_ends_the_short_pause(cicd, monkeypatch):
    monkeypatch.setattr(platform_metrics, "_hurry", {"cicd"})
    cicd.cluster.live_status = 500
    with pytest.raises(platform_metrics.SourceDegraded) as err:
        asyncio.run(platform_metrics._collect_cicd())
    assert err.value.reason.startswith("sync failed: HTTPStatusError(")
    assert platform_metrics._hurry == set()


def test_steady_cycle_rewrites_only_changed_and_unfinished_runs(cicd, caplog):
    c = cicd.cluster
    cicd.history_loaded(NOW)
    c.live["stuck"] = wf("stuck", "Running", NOW - timedelta(days=20))
    starts = {f"a{n}": NOW - timedelta(days=10, minutes=n) for n in range(30)}
    for uid, start in starts.items():
        c.archive[uid] = wf(uid, "Succeeded", start, start + timedelta(seconds=60))
    cicd.sync(NOW)
    loaded = NOW + timedelta(minutes=2)
    changed = NOW + timedelta(minutes=4)
    steady = NOW + timedelta(minutes=6)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="control_plane.platform_metrics"):
        cicd.sync(loaded)
        c.archive["a0"] = wf("a0", "Failed", starts["a0"], starts["a0"] + timedelta(seconds=120))
        cicd.sync(changed)
        cicd.sync(steady)
    lines = [m for m in caplog.messages if m.startswith("facts sync source=cicd_workflows ")]
    assert [re.search(r"archived=(\d+) archive=ok calls=\d+ upserted=(\d+)", line).groups() for line in lines] == [
        ("30", "31"), ("30", "2"), ("30", "1")]
    assert " lower=2026-11-08T11:50:00Z " in lines[2]
    rows = cicd.rows()
    assert store.utc(rows["a1"]["synced_at"]) == loaded
    assert (rows["a0"]["phase"], rows["a0"]["run_seconds"], store.utc(rows["a0"]["synced_at"])) == (
        "Failed", 120.0, changed)
    assert (store.utc(rows["stuck"]["synced_at"]), rows["stuck"]["missing_since"]) == (steady, None)
    assert dict(_by_phase(cicd.samples(steady))) == {"Succeeded": 29, "Failed": 1, "Running": 1}


def test_changed_only_statement_compares_the_workflow_fields():
    compared = [n for n in store._COMPARED if n in CicdWorkflowFact.__table__.c]
    assert compared == ["template", "phase", "started_at", "finished_at", "missing_since"]


def test_archive_off_counts_finished_live_runs_and_keeps_them(cicd, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "argo_server_url", "")
    c = cicd.cluster
    now = datetime.now(timezone.utc)
    c.live["a"] = wf("a", "Succeeded", now - timedelta(minutes=9), now - timedelta(minutes=5))
    c.live["b"] = wf("b", "Running", now - timedelta(minutes=2))
    assert _by_phase(cicd.collect()) == {"Succeeded": 1, "Running": 1}
    del c.live["a"]
    samples = cicd.collect()
    assert _by_phase(samples) == {"Succeeded": 1, "Running": 1}
    assert c.calls("archive") == []
    assert cicd.db.state(cicd_sync.HISTORY).initial_done is True
    assert cicd.db.state(cicd_sync.SOURCE).watermark is not None
    assert platform_metrics._hurry == set()


def test_paging_goes_beyond_twenty_pages_and_upserts_in_chunks(cicd):
    c = cicd.cluster
    cicd.history_loaded(NOW)
    for n in range(5000):
        start = NOW - timedelta(seconds=1 + n % 500)
        c.archive[f"a{n}"] = wf(f"a{n}", "Succeeded", start, start + timedelta(seconds=30))
    for n in range(450):
        c.live[f"l{n}"] = wf(f"l{n}", "Running", NOW - timedelta(seconds=30))
    cicd.db.statements.clear()
    result = cicd.sync(NOW)
    assert len(c.calls("archive")) == 25 and len(c.calls("live")) == 3
    assert len(cicd.rows()) == 5450 and result.active == [(["Running"], 450)]
    columns = len(CicdWorkflowFact.__table__.columns)
    inserts = [n // columns for sql, n in cicd.db.statements if sql.startswith("INSERT") and "cicd_workflow_fact (" in sql]
    assert inserts == [500] * 10 + [450]
    assert max(n for _sql, n in cicd.db.statements) <= 32_767


def test_template_falls_back_to_adhoc_and_active_counts_the_live_list(cicd):
    c = cicd.cluster
    cicd.history_loaded(NOW)
    start = NOW - timedelta(minutes=5)
    c.live["a"] = wf("a", "Running", start, template=None)
    c.live["b"] = wf("b", "Pending", start, template="from-label", ref="from-ref")
    c.live["c"] = wf("c", "", start, template="from-label")
    c.live["d"] = wf("d", "Succeeded", start, start + timedelta(minutes=1))
    c.archive["e"] = wf("e", "Running", start)
    samples = cicd.samples(NOW)
    rows = cicd.rows()
    assert [rows[u]["template"] for u in "abcd"] == ["adhoc", "from-ref", "from-label", "f2d-dbt-pr"]
    assert rows["c"]["phase"] == "Pending" and rows["a"]["name"] == "wf-a"
    assert dict((l[0], v) for l, v in samples["fast2dev_cicd_active"]) == {"Running": 1, "Pending": 2}


def test_workflow_without_start_or_with_an_over_long_field_is_skipped(cicd):
    c = cicd.cluster
    cicd.history_loaded(NOW)
    c.live["a"] = wf("a", "Running", None)
    c.live["a"]["metadata"]["creationTimestamp"] = (NOW - timedelta(minutes=1)).strftime(TS)
    c.live["b"] = wf("b", "Running", None)
    c.live["c"] = wf("c", "Running", NOW, template="t" * 254)
    c.live["d"] = wf("d" * 65, "Running", NOW)
    c.live["e"] = wf("e", "Running", NOW - timedelta(days=36))
    result = cicd.sync(NOW)
    assert set(cicd.rows()) == {"a"} and result.active == [(["Running"], 5)]


@pytest.mark.parametrize("status", [403, 404])
def test_refused_workflow_list_returns_nothing(cicd, status):
    cicd.cluster.live_status = status
    assert asyncio.run(platform_metrics._collect_cicd()) == []
    assert cicd.cluster.calls("archive") == [] and cicd.rows() == {}


def test_no_service_account_returns_nothing(cicd, monkeypatch, tmp_path):
    monkeypatch.setattr(cicd_sync, "SA_DIR", str(tmp_path / "missing"))
    assert asyncio.run(platform_metrics._collect_cicd()) == []
    assert cicd.cluster.requests == []


def test_old_rows_expire_in_batches(cicd):
    cicd.history_loaded(NOW)
    old = NOW - timedelta(days=35, seconds=1)
    rows = [{"uid": f"u{n}", "name": "n", "template": "t", "phase": "Succeeded", "started_at": old,
             "finished_at": None, "run_seconds": None, "missing_since": None, "synced_at": old} for n in range(2500)]
    rows.append({**rows[0], "uid": "kept", "started_at": NOW - timedelta(days=34)})
    cicd.db.run(lambda s: store.upsert_facts(s, CicdWorkflowFact, rows, changed_only=False))
    cicd.db.statements.clear()
    cicd.sync(NOW)
    assert set(cicd.rows()) == {"kept"}
    assert len([s for s, _n in cicd.db.statements if s.startswith("DELETE")]) == 3


def test_sync_logs_one_line_with_the_cycle_numbers(cicd, caplog):
    cicd.history_loaded(NOW)
    cicd.cluster.live["a"] = wf("a", "Running", NOW - timedelta(minutes=5))
    with caplog.at_level(logging.INFO, logger="control_plane.platform_metrics"):
        cicd.sync(NOW)
        cicd.cluster.archive_status = 500
        cicd.sync(NOW + timedelta(minutes=2))
    lines = [m for m in caplog.messages if m.startswith("facts sync source=cicd_workflows ")]
    assert lines[0].startswith("facts sync source=cicd_workflows live=1 archived=0 archive=ok calls=2 upserted=1 "
                               "missing=0 expired=0 slice=- lower=2026-11-28T11:50:00Z seconds=")
    assert " archive=failed " in lines[1] and " lower=2026-11-28T11:45:00Z " in lines[1]


@pytest.mark.parametrize("zone", ["UTC", "Europe/Vilnius", "Asia/Kolkata"])
def test_metric_values_equal_the_reference_algorithm(cicd, monkeypatch, zone):
    from app.config import settings

    monkeypatch.setattr(settings, "metrics_timezone", zone)
    now = datetime(2026, 12, 3, 10, 17, tzinfo=timezone.utc)
    rng = random.Random(11)
    c = cicd.cluster
    tz = platform_metrics._tz()
    local = now.astimezone(tz)
    midnight = datetime(local.year, local.month, local.day, tzinfo=tz).astimezone(timezone.utc)
    edges = [midnight, now - timedelta(days=1), now - timedelta(days=7), now - timedelta(days=14),
             now - timedelta(days=35)]
    starts = {now - timedelta(seconds=rng.randrange(60, 36 * 86400)) for _ in range(300)}
    starts |= {edge + timedelta(seconds=offset) for edge in edges for offset in (-301, 240)}
    for n, start in enumerate(sorted(s for s in starts if s < now)):
        template = rng.choice(["f2d-dbt-pr", "f2d-dbt-main", "f2d-e2e", None])
        kind = rng.random()
        if kind < 0.1:
            finished = None
        elif kind < 0.2:
            finished = start - timedelta(seconds=5)
        elif kind < 0.3:
            finished = start
        else:
            finished = start + timedelta(seconds=rng.randrange(1, 7200))
        phase = rng.choice(["Succeeded", "Succeeded", "Failed", "Error"]) if finished else "Failed"
        c.archive[f"u{n}"] = wf(f"u{n}", phase, start, finished, template=template)
    for n, phase in enumerate(["Running", "Running", "Pending", "Succeeded"]):
        start = now - timedelta(seconds=40 + n * 700)
        c.live[f"live{n}"] = wf(f"live{n}", phase, start, now if phase == "Succeeded" else None)

    actual = cicd.samples(now)
    expected = reference_metrics.cicd_samples([*c.archive.values(), *c.live.values()], now)
    assert list(actual) == [f[0] for f in FROZEN_FAMILIES] and set(expected) == set(actual)
    for name, rows in expected.items():
        want = {tuple(labels): value for labels, value in rows}
        got = {tuple(labels): value for labels, value in actual[name]}
        assert rows and len(got) == len(actual[name]), name
        assert set(got) == set(want), name
        for labels, value in want.items():
            assert got[labels] == pytest.approx(value, rel=1e-9, abs=1e-6), f"{name}{labels}"


def test_family_names_help_and_labels_are_unchanged():
    families = {key: [] for key, _doc, _labels in platform_metrics._CICD_FAMILIES}
    assert [(n, d, l) for n, d, l, _rows in platform_metrics._cicd_samples(families)] == FROZEN_FAMILIES


def test_statements_compile_for_asyncpg():
    since = NOW - timedelta(days=35)
    buckets = store.buckets_between(since, NOW, timezone.utc)
    statements = [store.q_runs_per_day(store.CICD_RUNS, since, buckets),
                  store.q_run_seconds_per_day(store.CICD_RUNS, since, buckets),
                  store.q_period_runs(store.CICD_RUNS, since, NOW - timedelta(hours=12), NOW),
                  store.q_last_runs(store.CICD_RUNS, since),
                  store.q_oldest_unfinished_workflow(),
                  store.mark_workflows_missing_stmt(NOW),
                  store.delete_batch_stmt(CicdWorkflowFact, CicdWorkflowFact.__table__.c.started_at < since)]
    compiled = [str(s.compile(dialect=asyncpg.dialect())) for s in statements]
    assert all("missing_since IS NULL" in sql for sql in compiled[:4])
    assert compiled[3].count("missing_since IS NULL") == 2
    assert "ORDER BY control_plane.cicd_workflow_fact.template, control_plane.cicd_workflow_fact.uid" in compiled[3]
    assert "missing_since=coalesce(control_plane.cicd_workflow_fact.missing_since, " in compiled[5]
    assert "phase IN " in compiled[4] and "synced_at < " in compiled[5]

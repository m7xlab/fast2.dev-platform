import pytest

from app import main, updater
from app.updater import ImageVersion

ENV = {"DATABASE_HOST": "db", "DATABASE_DB": "airbyte", "DATABASE_USER": "u", "DATABASE_PASSWORD": "p"}


def _hub(pages, matrix=None):
    def fetch(url):
        if url == updater.COMPATIBILITY_URL:
            return {"compatibleConnectors": [{"connectorDefinitionId": updater.DEFINITION_ID,
                                              "compatibilityMatrix": matrix or []}]}
        page = int(url.rsplit("page=", 1)[1])
        return {"results": [{"name": n, "digest": f"sha256:{n}"} for n in pages[page - 1]],
                "next": "more" if page < len(pages) else None}
    return fetch


class FakeDb:
    def __init__(self, rows, builder_sources):
        self.rows, self.sources, self.commits, self.closed = dict(rows), dict(builder_sources), 0, False
        self.pending = None

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        if self.pending:
            rows, sources = self.pending
            self.rows, self.sources = rows, sources
        self.pending, self.commits = None, self.commits + 1

    def rollback(self):
        self.pending = None

    def close(self):
        self.closed = True


class FakeCursor:
    def __init__(self, db):
        self.db, self.result, self.rowcount = db, [], 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        db = self.db
        rows, sources = db.pending or (dict(db.rows), dict(db.sources))
        if sql == updater.CURRENT_SQL:
            self.result = [(m, v, s) for m, (v, s) in rows.items()]
        elif sql == updater.COUNT_SQL:
            self.result = [(sum(1 for t in sources.values() if t == params["old"]),)]
        elif sql == updater.MOVE_SQL:
            moved = [k for k, t in sources.items() if t == params["old"]]
            for k in moved:
                sources[k] = params["new"]
            self.rowcount = len(moved)
            db.pending = (rows, sources)
        elif sql == updater.UPSERT_SQL:
            rows[params["major"]] = (params["version"], params["sha"])
            db.pending = (rows, sources)

    def fetchall(self):
        return self.result

    def fetchone(self):
        return self.result[0]


def test_latest_per_major_reads_newest_first_and_stops_at_the_anonymous_limit():
    urls = []
    pages = [["latest", "7.50.0", "7.49.1", "6.61.6"], ["7.9.0", "5.17.0", "5.2.0-dev"]] + [["0.1.0"]] * 20
    hub = _hub(pages)
    latest = updater.latest_per_major(lambda u: (urls.append(u), hub(u))[1])
    assert {m: v.version for m, v in latest.items()} == {7: "7.50.0", 6: "6.61.6", 5: "5.17.0", 0: "0.1.0"}
    assert len(urls) == updater.MAX_PAGES and all("ordering=last_updated" in u for u in urls)


def test_versions_compare_as_numbers():
    assert updater.latest_per_major(_hub([["6.9.0", "6.10.0", "6.61.6", "6.7.12"]]))[6].version == "6.61.6"


def test_compatibility_rules():
    assert updater.is_compatible("7.50.0", [], "2.6.0") == (True, "")
    blocked = [{"connectorVersion": ">=7.50.0", "blocked": True}]
    assert updater.is_compatible("7.50.0", blocked, "2.6.0")[0] is False
    assert updater.is_compatible("7.49.0", blocked, "2.6.0")[0] is True
    needs = [{"connectorVersion": "^7.0.0", "airbyteVersion": ">=2.7.0", "blocked": False}]
    assert updater.is_compatible("7.50.0", needs, "2.6.0") == (False, "needs Airbyte >=2.7.0, running 2.6.0")
    assert updater.is_compatible("7.50.0", needs, "2.7.1")[0] is True
    assert updater.is_compatible("6.1.0", needs, "2.6.0")[0] is True
    assert updater.is_compatible("7.0.0", [{"connectorVersion": "weird!!"}], "2.6.0")[0] is False


def test_plan_never_downgrades_and_writes_sha_changes():
    current = {7: ImageVersion(7, "7.51.0", "x"), 6: ImageVersion(6, "6.1.0", "old")}
    latest = {7: ImageVersion(7, "7.50.0", "y"), 6: ImageVersion(6, "6.1.0", "new")}
    assert updater.plan(current, latest, [], None) == [(latest[6], current[6])]


def test_run_writes_each_major_and_moves_builder_sources():
    db = FakeDb({4: ("4.3.0", "sha256:4.3.0"), 7: ("7.27.0", "sha256:7.27.0")},
                {"src-a": "7.27.0", "src-b": "7.27.0", "src-c": "4.3.0", "other": "6.1.0"})
    settings = main.Settings.from_env(ENV)
    hub = _hub([["7.50.0", "7.27.0", "4.6.2", "4.3.0"]])
    assert main.run_once(settings, fetch=hub, connect=lambda: db) == 2
    assert db.rows == {4: ("4.6.2", "sha256:4.6.2"), 7: ("7.50.0", "sha256:7.50.0")}
    assert db.sources == {"src-a": "7.50.0", "src-b": "7.50.0", "src-c": "4.6.2", "other": "6.1.0"}
    assert db.closed
    assert main.run_once(settings, fetch=hub, connect=lambda: db) == 0


def test_dry_run_writes_nothing():
    db = FakeDb({7: ("7.27.0", "sha256:7.27.0")}, {"src-a": "7.27.0"})
    settings = main.Settings.from_env({**ENV, "DRY_RUN": "true"})
    assert main.run_once(settings, fetch=_hub([["7.50.0"]]), connect=lambda: db) == 1
    assert db.rows == {7: ("7.27.0", "sha256:7.27.0")} and db.sources == {"src-a": "7.27.0"}


def test_settings_defaults_and_validation():
    settings = main.Settings.from_env(ENV)
    assert (settings.interval_hours, settings.first_run_delay_seconds, settings.dry_run) == (24, 60, False)
    assert main.Settings.from_env({**ENV, "INTERVAL_HOURS": "6"}).interval_hours == 6
    with pytest.raises(ValueError, match="INTERVAL_HOURS"):
        main.Settings.from_env({**ENV, "INTERVAL_HOURS": "0"})
    with pytest.raises(ValueError, match="DATABASE_PASSWORD"):
        main.Settings.from_env({k: v for k, v in ENV.items() if k != "DATABASE_PASSWORD"})


def test_docker_hub_token_is_sent_only_to_docker_hub(monkeypatch):
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, *a):
            return b"{}"

    def urlopen(request, timeout):
        seen[request.full_url] = request.get_header("Authorization")
        return Response()

    monkeypatch.setattr(updater.urllib.request, "urlopen", urlopen)
    fetch = updater.http_fetcher("tok")
    fetch(updater.TAGS_URL.format(repo=updater.REPOSITORY, page=1))
    fetch(updater.COMPATIBILITY_URL)
    assert seen[updater.TAGS_URL.format(repo=updater.REPOSITORY, page=1)] == "Bearer tok"
    assert seen[updater.COMPATIBILITY_URL] is None

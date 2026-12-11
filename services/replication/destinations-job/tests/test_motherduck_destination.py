"""MotherDuck is created through Airbyte's public API by definition id, which also identifies existing ones."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import data_replication_destination as job  # noqa: E402

DEF_ID = "042ee9b5-eb98-4e99-a4e5-3f0d573bee66"


class FakeAirbyte:
    def __init__(self, existing=()):
        self.destinations = list(existing)
        self.posted = []

    def get(self, url, headers=None):
        if "/definitions/destinations" in url:
            return SimpleNamespace(status_code=200, json=lambda: {"data": [{"name": "BigQuery", "id": "bq"}, {"name": "MotherDuck", "id": DEF_ID}]})
        return SimpleNamespace(status_code=200, json=lambda: {"data": self.destinations})

    def post(self, url, json=None, headers=None):
        self.posted.append(json)
        return SimpleNamespace(status_code=200, text="", json=lambda: {})


def test_creates_by_definition_id_without_a_destination_type(monkeypatch):
    api = FakeAirbyte()
    monkeypatch.setattr(job, "requests", api)
    did = job.get_motherduck_definition_id("http://a", "ws")
    assert did == DEF_ID
    assert job.get_existing_data_replication_motherduck_destinations("http://a", "ws", "analytics", did) is False
    assert job.create_motherduck_destination("http://a", "ws", "MotherDuck_Data_Destination", "analytics", "raw", "tok", did) == 200
    body = api.posted[0]
    assert body["definitionId"] == DEF_ID
    assert "destinationType" not in body["configuration"]
    assert body["configuration"]["destination_path"] == "md:analytics"


def test_existing_destination_is_matched_by_definition_id_and_path(monkeypatch):
    api = FakeAirbyte([{"destinationType": "", "definitionId": DEF_ID, "configuration": {"destination_path": "md:analytics"}}])
    monkeypatch.setattr(job, "requests", api)
    assert job.get_existing_data_replication_motherduck_destinations("http://a", "ws", "analytics", DEF_ID) is True
    assert job.get_existing_data_replication_motherduck_destinations("http://a", "ws", "other", DEF_ID) is False


class FakeDuck:
    def __init__(self, existing):
        self.existing, self.sql, self.config = existing, [], None

    def connect(self, path, config=None):
        self.config = config
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.sql.append(sql)
        return SimpleNamespace(fetchone=lambda: (1 if params and params[0] in self.existing else 0,))


def test_missing_database_is_created(monkeypatch):
    duck = FakeDuck(existing=set())
    monkeypatch.setitem(sys.modules, "duckdb", duck)
    assert job.ensure_motherduck_database("m7xlab_data", "tok") is True
    assert 'CREATE DATABASE IF NOT EXISTS "m7xlab_data"' in duck.sql
    assert duck.config["motherduck_token"] == "tok"


def test_existing_database_is_kept(monkeypatch, capsys):
    duck = FakeDuck(existing={"m7xlab_data"})
    monkeypatch.setitem(sys.modules, "duckdb", duck)
    assert job.ensure_motherduck_database("m7xlab_data", "tok") is True
    assert "already exists" in capsys.readouterr().out


def test_unsafe_database_name_is_rejected(monkeypatch):
    duck = FakeDuck(existing=set())
    monkeypatch.setitem(sys.modules, "duckdb", duck)
    assert job.ensure_motherduck_database('x"; drop', "tok") is False
    assert duck.sql == []


def test_errors_never_print_the_token(monkeypatch, capsys):
    class Boom(FakeDuck):
        def execute(self, sql, params=None):
            raise RuntimeError("auth failed for token secret-tok")
    monkeypatch.setitem(sys.modules, "duckdb", Boom(set()))
    assert job.ensure_motherduck_database("m7xlab_data", "secret-tok") is False
    assert "secret-tok" not in capsys.readouterr().out

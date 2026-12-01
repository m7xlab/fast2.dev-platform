from fast2dev_lightdash_init import db


class FakeCursor:
    def __init__(self, fetch=None, fail=None):
        self.fetch = fetch
        self.fail = fail
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        if self.fail:
            raise self.fail
        self.statements.append((sql, params))

    def fetchone(self):
        return self.fetch


class FakeConn:
    def __init__(self, cursor):
        self._cursor = cursor
        self.committed = False
        self.rolled = False

    def cursor(self):
        return self._cursor

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled = True


def test_schema_ready_exists():
    conn = FakeConn(FakeCursor(fetch=(1,)))
    assert db.schema_ready(conn) is False


def test_schema_ready_empty():
    conn = FakeConn(FakeCursor(fetch=None))
    assert db.schema_ready(conn) is True


def test_create_organization_sql():
    cur = FakeCursor(fetch=("uuid-1",))
    conn = FakeConn(cur)
    db.create_organization(conn, "acme.fast2.dev", "a" * 64)
    assert conn.committed
    assert any("organizations" in sql for sql, _ in cur.statements)
    assert any("organization_allowed_email_domains" in sql for sql, _ in cur.statements)
    trigger = [sql for sql, _ in cur.statements if "update_first_user_role" in sql][0]
    assert "a" * 64 in trigger
    assert "Acme" in cur.statements[0][1]

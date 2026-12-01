import hashlib

from click.testing import CliRunner

from fast2dev_lightdash_init.cli import main, token_hash
from fast2dev_lightdash_init.util import InitError, assert_sha256_hex


def test_missing_token():
    result = CliRunner().invoke(main, ["--attempts", "1", "--interval", "0"])
    assert result.exit_code == 1
    assert "BI_CUSTOMER_ROOT_USER_API_TOKEN" in result.output


def test_token_hash_is_sha256():
    digest = token_hash("secret")
    assert digest == hashlib.sha256(b"secret").hexdigest()
    assert_sha256_hex(digest)


def test_reject_non_hex_hash():
    try:
        assert_sha256_hex("not-a-hash")
    except InitError:
        pass
    else:
        raise AssertionError("expected InitError")


def test_org_already_exists(monkeypatch):
    monkeypatch.setenv("BI_CUSTOMER_ROOT_USER_API_TOKEN", "token")
    monkeypatch.setenv("BI_CUSTOMER_ROOT_DOMAIN", "acme.fast2.dev")

    class Conn:
        def close(self):
            pass

    monkeypatch.setattr("fast2dev_lightdash_init.db.connect", lambda: Conn())
    monkeypatch.setattr("fast2dev_lightdash_init.db.schema_ready", lambda conn: False)
    created = []
    monkeypatch.setattr("fast2dev_lightdash_init.db.create_organization", lambda *a, **k: created.append(a))

    result = CliRunner().invoke(main, ["--attempts", "1", "--interval", "0"])
    assert result.exit_code == 0, result.output
    assert "already exists" in result.output
    assert created == []


def test_create_org(monkeypatch):
    monkeypatch.setenv("BI_CUSTOMER_ROOT_USER_API_TOKEN", "token")
    monkeypatch.setenv("BI_CUSTOMER_ROOT_DOMAIN", "acme.fast2.dev")

    class Conn:
        def close(self):
            pass

    seen = []

    def create(conn, domain, digest):
        seen.append((domain, digest))

    monkeypatch.setattr("fast2dev_lightdash_init.db.connect", lambda: Conn())
    monkeypatch.setattr("fast2dev_lightdash_init.db.schema_ready", lambda conn: True)
    monkeypatch.setattr("fast2dev_lightdash_init.db.create_organization", create)

    result = CliRunner().invoke(main, ["--attempts", "1", "--interval", "0"])
    assert result.exit_code == 0, result.output
    assert seen[0][0] == "acme.fast2.dev"
    assert seen[0][1] == hashlib.sha256(b"token").hexdigest()


def test_waits_then_gives_up(monkeypatch):
    monkeypatch.setenv("BI_CUSTOMER_ROOT_USER_API_TOKEN", "token")
    sleeps = []
    monkeypatch.setattr("fast2dev_lightdash_init.cli.time.sleep", lambda s: sleeps.append(s))

    class Conn:
        def close(self):
            pass

    monkeypatch.setattr("fast2dev_lightdash_init.db.connect", lambda: Conn())
    monkeypatch.setattr("fast2dev_lightdash_init.db.schema_ready", lambda conn: None)

    result = CliRunner().invoke(main, ["--attempts", "2", "--interval", "0"])
    assert result.exit_code == 1
    assert "not ready" in result.output
    assert sleeps == [0]

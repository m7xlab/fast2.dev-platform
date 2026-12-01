from fast2dev_ci.util import _display_cmd, print_table, redact


def test_redact_strips_https_userinfo():
    assert redact("https://ci-bot:s3cr3t@github.com/acme/data.git") == "https://github.com/acme/data.git"
    assert redact("clone https://oauth2@gitlab.example/a/b.git done") == "clone https://gitlab.example/a/b.git done"


def test_display_cmd_redacts_remote_url():
    shown = _display_cmd(["git", "clone", "https://x-access-token:tok@github.com/acme/repo.git", "/work/src"])
    assert "tok" not in shown
    assert "x-access-token" not in shown
    assert "github.com/acme/repo.git" in shown


def test_print_table_aligns_columns(capsys):
    print_table(("file", "result"), [("models/a.sql", "PASS")])
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip()]
    assert "file" in lines[0] and "result" in lines[0]
    assert "----" in lines[1]
    assert "models/a.sql" in lines[2] and "PASS" in lines[2]

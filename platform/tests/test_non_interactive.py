"""--non-interactive: every question takes its default, nothing waits for a terminal."""
import click
import pytest

from cli import wizard


@pytest.fixture()
def non_interactive(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a terminal prompt was shown in non-interactive mode")

    monkeypatch.setattr(click, "prompt", refuse)
    monkeypatch.setattr(click, "confirm", refuse)
    monkeypatch.setattr(wizard, "masked_input", refuse)
    monkeypatch.setattr(wizard, "_get_questionary", refuse)
    wizard.set_non_interactive(True)
    yield
    wizard.set_non_interactive(False)


def test_select_uses_the_given_default_or_the_first_choice(non_interactive, capsys):
    assert wizard.safe_select("Modify DAG repository URL?", ["Yes", "No"], default="No") == "No"
    assert wizard.safe_select("Run phases automatically?", ["auto", "phased"]) == "auto"
    assert "🤖 Modify DAG repository URL? -> No" in capsys.readouterr().out


def test_input_returns_its_default(non_interactive):
    assert wizard.safe_input("Enter RustFS Storage Class:", default="standard-rwo-xfs") == "standard-rwo-xfs"
    assert wizard.safe_input("Optional value:") == ""
    assert wizard.prompt_text("Policy:", default="upsert-only", choices=["upsert-only", "sync"]) == "upsert-only"


def test_required_answer_missing_fails_clearly(non_interactive):
    with pytest.raises(wizard.MissingAnswer, match="Enter DAG repository URL"):
        wizard.safe_input("Enter DAG repository URL:", required=True)


def test_credentials_are_never_echoed(non_interactive, capsys):
    assert wizard.safe_input_long_credential("Git token:", default="tok-123") == "tok-123"
    assert wizard.masked_text("SMTP password:") == ""
    out = capsys.readouterr().out
    assert "tok-123" not in out and "<hidden>" in out


def test_confirmations_take_their_default(non_interactive):
    assert wizard._confirm_yes("Issue a wildcard cert?", default=True, simple_input=True) is True
    assert wizard._confirm_yes("Use staging?", default=False, simple_input=False) is False


def test_deployment_manager_switches_the_mode_on(monkeypatch):
    from types import SimpleNamespace

    from cli.main import DeploymentManager

    monkeypatch.setattr(wizard, "_NON_INTERACTIVE", False)
    DeploymentManager(SimpleNamespace(config={}), non_interactive=True)
    assert wizard.is_non_interactive()
    wizard.set_non_interactive(False)


def test_interactive_mode_still_asks(monkeypatch):
    wizard.set_non_interactive(False)
    monkeypatch.setattr(click, "prompt", lambda *a, **k: "typed")
    assert wizard.safe_input("Anything:") == "typed"


def test_non_interactive_requires_a_config_file(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from cli.main import cli

    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli, ["--non-interactive", "--state-file", str(tmp_path / "s.json")])
    assert result.exit_code == 2
    assert "--non-interactive needs a configuration file" in result.output

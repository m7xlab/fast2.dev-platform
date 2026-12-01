"""f2dev launcher: subcommand mapping, workspace selection and sync, wheel bundle filter."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

PLATFORM = Path(__file__).resolve().parents[1]
REPO = PLATFORM.parent
sys.path.insert(0, str(PLATFORM))

from f2dev import launcher  # noqa: E402


def test_every_command_maps_to_a_real_cli_option():
    main_src = (PLATFORM / "cli" / "main.py").read_text() + (PLATFORM / "cli.py").read_text()
    for cmd, (flags, _help) in launcher.COMMANDS.items():
        for flag in flags:
            assert f"'{flag}'" in main_src or f'"{flag}"' in main_src, f"{cmd}: {flag} is not a cli.py option"


def test_help_and_version(capsys):
    assert launcher.main([]) == 0
    out = capsys.readouterr().out
    for cmd in launcher.COMMANDS:
        assert f"  {cmd}" in out
    assert launcher.main(["--version"]) == 0
    assert capsys.readouterr().out.startswith("f2dev ")


def test_unknown_command_fails(capsys):
    assert launcher.main(["deploy-everything"]) == 2


def test_restore_needs_url(capsys):
    assert launcher.main(["restore"]) == 2


def test_subcommand_forwards_flags(monkeypatch, tmp_path):
    seen = {}

    def fake_call(argv, cwd, env):
        seen.update(argv=argv, cwd=cwd, env=env)
        return 0

    monkeypatch.setattr(launcher, "workspace", lambda force_sync=False: REPO)
    monkeypatch.setattr(launcher.subprocess, "call", fake_call)
    assert launcher.main(["upgrade", "--services", "control_plane"]) == 0
    assert seen["argv"][1:] == [str(PLATFORM / "cli.py"), "--upgrade", "--services", "control_plane"]
    assert seen["cwd"] == PLATFORM
    assert seen["env"]["F2DEV_PROG"] == "f2dev" and seen["env"]["F2DEV_COMMAND"] == "upgrade"

    assert launcher.main(["restore", "https://example.com/r.git", "--key-file", "k"]) == 0
    assert seen["argv"][2:] == ["--from-repo", "https://example.com/r.git", "--key-file", "k"]


def test_checkout_detected_from_subfolder():
    assert launcher._checkout(PLATFORM / "cli") == REPO


def test_sync_copies_updates_and_never_deletes(tmp_path):
    bundle, home = tmp_path / "bundle", tmp_path / "home"
    (bundle / "platform").mkdir(parents=True)
    (bundle / "platform" / "cli.py").write_text("v1")
    home.mkdir()
    (home / "platform").mkdir()
    (home / "platform" / "customer_state.json").write_text("keep")

    assert launcher.sync_workspace(bundle, home, "1.0.0") == 1
    assert launcher.sync_workspace(bundle, home, "1.0.0") == 0  # same version: no work

    (bundle / "platform" / "cli.py").write_text("v2")
    assert launcher.sync_workspace(bundle, home, "1.1.0") == 1
    assert (home / "platform" / "cli.py").read_text() == "v2"
    assert (home / "platform" / "customer_state.json").read_text() == "keep"


@pytest.mark.skipif(importlib.util.find_spec("hatchling") is None or importlib.util.find_spec("pathspec") is None,
                    reason="hatchling/pathspec not installed")
def test_wheel_bundle_ships_sources_only():
    spec = importlib.util.spec_from_file_location("hatch_bundle", REPO / "scripts" / "hatch_bundle.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    files = set(mod.bundle_files(REPO).values())
    b = "f2dev/_bundle"
    assert f"{b}/platform/cli.py" in files
    assert f"{b}/platform/cli/config/images.json" in files
    assert f"{b}/terraform-modules/google_cloud/gke-cluster/main.tf" in files
    assert f"{b}/platform/charts/infra_services_charts/idp_sso_manager/realm_template.json" in files
    assert f"{b}/platform/utils/templates/git_repo_templates/dbt_data_model/repository_structure/AGENTS.md" in files
    bad = [f for f in files if any(x in f for x in (
        "/cli/state/", "_bundle/platform/tests/", ".venv", "__pycache__", ".tfstate", "data_lakehouse", "data_studio",
        "_realm.json", "/f2dev/_bundle/platform/f2dev/"))]
    assert not bad, bad

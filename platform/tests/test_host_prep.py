#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tests for platform.utils.host_prep.

Run with::

    cd platform
    python -m unittest discover -s tests -v

All subprocess / shutil.which side effects are mocked — these tests
must never modify the host or hit the network.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

# Make `cli.precheck` importable when running the tests
# from the `platform/` directory.
_HERE = Path(__file__).resolve().parent
_PLATFORM_ROOT = _HERE.parent
if str(_PLATFORM_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLATFORM_ROOT))

from cli import precheck as host_prep  # noqa: E402
from cli.precheck import (  # noqa: E402
    PlatformInfo,
    PrecheckResult,
    PrereqStatus,
    ToolSpec,
    _parse_version,
    _run,
    _version_ge,
    check_external_tools,
    check_python_packages,
    check_python_runtime,
    detect_platform,
    install_python_packages,
    is_in_venv,
    result_to_json,
    run_precheck,
)


class TestVersionParsing(unittest.TestCase):
    def test_parse_simple_semver(self) -> None:
        self.assertEqual(_parse_version("v1.2.3"), "1.2.3")
        self.assertEqual(_parse_version("1.2.3"), "1.2.3")
        self.assertEqual(_parse_version("0.84.6"), "0.84.6")

    def test_parse_embedded_version(self) -> None:
        self.assertEqual(_parse_version("Client Version: v1.30.0"), "1.30.0")
        self.assertEqual(_parse_version("Terraform v1.7.4\non linux_amd64"), "1.7.4")
        self.assertEqual(_parse_version("terragrunt v0.84.6"), "0.84.6")

    def test_parse_two_part(self) -> None:
        self.assertEqual(_parse_version("kubectl v1.30"), "1.30.0")

    def test_parse_no_version(self) -> None:
        self.assertIsNone(_parse_version(""))
        self.assertIsNone(_parse_version("not a version"))

    def test_version_ge(self) -> None:
        self.assertTrue(_version_ge("1.2.3", "1.2.3"))
        self.assertTrue(_version_ge("1.2.4", "1.2.3"))
        self.assertTrue(_version_ge("2.0.0", "1.99.0"))
        self.assertTrue(_version_ge("0.84.6", "0.84.0"))
        self.assertTrue(_version_ge("0.85.0", "0.84.0"))
        self.assertFalse(_version_ge("0.83.0", "0.84.0"))
        self.assertFalse(_version_ge("1.0.0", "1.0.1"))
        self.assertFalse(_version_ge(None, "1.0.0"))


class TestPrereqStatus(unittest.TestCase):
    def test_ok_requires_both_installed_and_version(self) -> None:
        s = PrereqStatus(tool="x", category="tool", installed=True, version_ok=True)
        self.assertTrue(s.ok)
        s = PrereqStatus(tool="x", category="tool", installed=True, version_ok=False)
        self.assertFalse(s.ok)
        s = PrereqStatus(tool="x", category="tool", installed=False, version_ok=False)
        self.assertFalse(s.ok)

    def test_to_row_marks(self) -> None:
        ok = PrereqStatus(tool="kubectl", category="tool",
                          installed=True, version_ok=True,
                          detected_version="1.30.0", path="/usr/bin/kubectl")
        self.assertIn("✅", ok.to_row())
        self.assertIn("1.30.0", ok.to_row())

        old = PrereqStatus(tool="terragrunt", category="tool",
                           installed=True, version_ok=False,
                           detected_version="0.80.0", required_version="0.84.0")
        self.assertIn("⚠️", old.to_row())
        self.assertIn("0.80.0", old.to_row())
        self.assertIn("0.84.0", old.to_row())

        missing = PrereqStatus(tool="gcloud", category="tool",
                               installed=False, version_ok=False)
        self.assertIn("❌", missing.to_row())
        self.assertIn("not found", missing.to_row())


class TestPlatformDetection(unittest.TestCase):
    def test_detect_platform_returns_platform_info(self) -> None:
        info = detect_platform()
        self.assertIsInstance(info, PlatformInfo)
        self.assertIn(info.os, ("linux", "darwin", "windows", "other"))
        # arch is non-empty string
        self.assertTrue(info.arch)
        # booleans consistent
        self.assertEqual(info.is_linux, info.os == "linux")
        self.assertEqual(info.is_macos, info.os == "darwin")
        self.assertEqual(info.is_windows, info.os == "windows")
        if info.is_wsl:
            self.assertTrue(info.is_linux)


class TestPythonRuntime(unittest.TestCase):
    def test_python_runtime_ok_on_test_machine(self) -> None:
        s = check_python_runtime()
        # The test suite requires Python 3.9+ to run; we must be passing.
        self.assertTrue(s.installed)
        self.assertTrue(s.version_ok, msg=f"Python runtime failed: {s}")
        self.assertEqual(s.category, "runtime")
        self.assertIsNotNone(s.detected_version)
        self.assertEqual(s.path, sys.executable)


class TestPythonPackages(unittest.TestCase):
    def test_check_with_temp_requirements_file(self) -> None:
        """check_python_packages should report nothing for a non-existent req file."""
        # NB: the function default is bound at def-time, so we pass the
        # iterable explicitly rather than patching the module attr.
        results = check_python_packages((Path("/nonexistent/requirements.txt"),))
        self.assertEqual(results, [])

    def test_check_real_requirements(self) -> None:
        """check_python_packages should at least return *some* statuses
        when scanning the real platform/requirements.txt — Flask, click,
        pyyaml etc. are likely to be installed in the test env."""
        real_files = [p for p in host_prep.REQUIREMENTS_FILES if p.is_file()]
        if not real_files:
            self.skipTest("no real requirements files to scan")
        results = check_python_packages(real_files)
        # Every status must be a PrereqStatus
        for s in results:
            self.assertIsInstance(s, PrereqStatus)
            self.assertEqual(s.category, "python-package")
        # Names should be non-empty
        self.assertTrue(all(s.tool for s in results))

    def test_install_calls_pip(self) -> None:
        fake_file = self._write_tmp_requirements("flask\nclick\n")
        proc = mock.Mock(stdout=io.StringIO("Successfully installed flask\n"))
        proc.wait.return_value = 0
        with mock.patch("subprocess.run") as mrun, \
                mock.patch("subprocess.Popen", return_value=proc) as mpopen:
            mrun.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            actions = install_python_packages([fake_file])
        self.assertTrue(any("requirements" in a for a in actions))
        self.assertEqual(mrun.call_count, 1)
        self.assertIn("--upgrade", mrun.call_args.args[0])
        self.assertEqual(mpopen.call_count, 1)
        self.assertIn(str(fake_file), mpopen.call_args.args[0])

    def test_install_raises_on_pip_failure(self) -> None:
        fake_file = self._write_tmp_requirements("flask\n")
        proc = mock.Mock(stdout=io.StringIO("ERROR: no matching distribution\n"))
        proc.wait.return_value = 1
        with mock.patch("subprocess.run"), \
                mock.patch("subprocess.Popen", return_value=proc):
            with self.assertRaises(RuntimeError) as ctx:
                install_python_packages([fake_file])
        self.assertIn("no matching distribution", str(ctx.exception))

    def _write_tmp_requirements(self, content: str) -> Path:
        import tempfile
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        p = Path(td.name) / "requirements.txt"
        p.write_text(content)
        return p


class TestExternalTools(unittest.TestCase):
    def _make_spec(self, name: str = "fake-tool",
                   min_version: str | None = None) -> ToolSpec:
        return ToolSpec(
            name=name,
            min_version=min_version,
            apt_package=None,
            brew_package=None,
            download_url=None,
            install_hint=f"install {name} manually",
        )

    def test_missing_tool_reports_not_installed(self) -> None:
        spec = self._make_spec("definitely-not-installed-xyz")
        with mock.patch("shutil.which", return_value=None):
            results = check_external_tools([spec])
        self.assertEqual(len(results), 1)
        s = results[0]
        self.assertFalse(s.installed)
        self.assertFalse(s.version_ok)
        self.assertIn("not found on PATH", s.error or "")
        self.assertEqual(s.install_hint, "install definitely-not-installed-xyz manually")

    def test_present_tool_with_min_version_ok(self) -> None:
        spec = self._make_spec("kubectl", min_version="1.20.0")
        with mock.patch("shutil.which", return_value="/usr/bin/kubectl"), \
             mock.patch.object(host_prep, "_run") as mrun:
            mrun.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="Client Version: v1.30.0", stderr=""
            )
            results = check_external_tools([spec])
        s = results[0]
        self.assertTrue(s.installed)
        self.assertTrue(s.version_ok)
        self.assertEqual(s.detected_version, "1.30.0")
        self.assertEqual(s.path, "/usr/bin/kubectl")

    def test_present_tool_below_minimum(self) -> None:
        spec = self._make_spec("terragrunt", min_version="0.84.0")
        with mock.patch("shutil.which", return_value="/usr/bin/terragrunt"), \
             mock.patch.object(host_prep, "_run") as mrun:
            mrun.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="terragrunt v0.80.0", stderr=""
            )
            results = check_external_tools([spec])
        s = results[0]
        self.assertTrue(s.installed)
        self.assertFalse(s.version_ok)
        self.assertIn("0.80.0", s.error or "")
        self.assertIn("0.84.0", s.error or "")

    def test_present_tool_unparseable_version(self) -> None:
        spec = self._make_spec("weird", min_version="1.0.0")
        with mock.patch("shutil.which", return_value="/usr/bin/weird"), \
             mock.patch.object(host_prep, "_run") as mrun:
            mrun.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="???", stderr=""
            )
            results = check_external_tools([spec])
        s = results[0]
        self.assertTrue(s.installed)
        self.assertFalse(s.version_ok)


class TestRunPrecheck(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(
            host_prep, "ensure_gke_auth_plugin",
            return_value=PrereqStatus(
                tool="gke-gcloud-auth-plugin", category="tool",
                installed=True, version_ok=True,
            ),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_fast_path_all_green(self) -> None:
        # Force check_python_runtime to ok, packages ok, tools ok.
        with mock.patch.object(host_prep, "check_python_runtime",
                               return_value=PrereqStatus(
                                   tool="python", category="runtime",
                                   installed=True, version_ok=True,
                                   detected_version="3.12.3",
                               )), \
             mock.patch.object(host_prep, "check_python_packages",
                               return_value=[]), \
             mock.patch.object(host_prep, "check_external_tools",
                               return_value=[
                                   PrereqStatus(tool="kubectl", category="tool",
                                                installed=True, version_ok=True,
                                                detected_version="1.30.0",
                                                path="/usr/bin/kubectl"),
                               ]):
            r = run_precheck(interactive=False)
        self.assertTrue(r.ready)
        self.assertEqual(r.actions_taken, [])

    def test_missing_tool_prompts_when_interactive(self) -> None:
        missing = PrereqStatus(tool="kubectl", category="tool",
                               installed=False, version_ok=False,
                               install_hint="install kubectl")
        with mock.patch.object(host_prep, "check_python_runtime",
                               return_value=PrereqStatus(
                                   tool="python", category="runtime",
                                   installed=True, version_ok=True,
                                   detected_version="3.12.3",
                               )), \
             mock.patch.object(host_prep, "check_python_packages",
                               return_value=[]), \
             mock.patch.object(host_prep, "check_external_tools",
                               side_effect=[[missing], [PrereqStatus(
                                   tool="kubectl", category="tool",
                                   installed=True, version_ok=True,
                                   path="/usr/bin/kubectl",
                               )]]), \
             mock.patch.object(host_prep, "_prompt_yes_no",
                               return_value="yes"), \
             mock.patch.object(host_prep, "install_external_tool",
                               return_value=True) as minstall:
            r = run_precheck(interactive=True, auto_install_tools=False)
        self.assertTrue(r.ready)
        self.assertIn("installed kubectl", r.actions_taken)
        minstall.assert_called_once()

    def test_missing_tool_declined(self) -> None:
        missing = PrereqStatus(tool="kubectl", category="tool",
                               installed=False, version_ok=False,
                               install_hint="install kubectl")
        with mock.patch.object(host_prep, "check_python_runtime",
                               return_value=PrereqStatus(
                                   tool="python", category="runtime",
                                   installed=True, version_ok=True,
                               )), \
             mock.patch.object(host_prep, "check_python_packages",
                               return_value=[]), \
             mock.patch.object(host_prep, "check_external_tools",
                               return_value=[missing]), \
             mock.patch.object(host_prep, "_prompt_yes_no",
                               return_value="no"):
            r = run_precheck(interactive=True, auto_install_tools=False)
        self.assertFalse(r.ready)
        self.assertIn("install kubectl", r.missing_actionable)

    def test_auto_install_python_when_missing(self) -> None:
        # First call: missing pkg. Second call: present.
        missing = PrereqStatus(tool="flask", category="python-package",
                               installed=False, version_ok=False)
        present = PrereqStatus(tool="flask", category="python-package",
                               installed=True, version_ok=True,
                               detected_version="3.0.0")
        with mock.patch.object(host_prep, "check_python_runtime",
                               return_value=PrereqStatus(
                                   tool="python", category="runtime",
                                   installed=True, version_ok=True,
                               )), \
             mock.patch.object(host_prep, "check_python_packages",
                               side_effect=[[missing], [present]]), \
             mock.patch.object(host_prep, "install_python_packages",
                               return_value=["pip install flask"]) as minstall, \
             mock.patch.object(host_prep, "check_external_tools",
                               return_value=[]):
            r = run_precheck(interactive=False, auto_install_python=True)
        self.assertTrue(r.ready)
        self.assertIn("pip install flask", r.actions_taken)
        minstall.assert_called_once()

    def test_skipped_when_auto_install_python_false(self) -> None:
        missing = PrereqStatus(tool="flask", category="python-package",
                               installed=False, version_ok=False)
        with mock.patch.object(host_prep, "check_python_runtime",
                               return_value=PrereqStatus(
                                   tool="python", category="runtime",
                                   installed=True, version_ok=True,
                               )), \
             mock.patch.object(host_prep, "check_python_packages",
                               return_value=[missing]), \
             mock.patch.object(host_prep, "check_external_tools",
                               return_value=[]):
            r = run_precheck(interactive=False, auto_install_python=False)
        self.assertFalse(r.ready)
        # Should NOT have called install
        self.assertEqual(r.actions_taken, [])

    def test_only_filter_limits_install_targets(self) -> None:
        kubectl = PrereqStatus(tool="kubectl", category="tool",
                               installed=False, version_ok=False,
                               install_hint="install kubectl")
        helm = PrereqStatus(tool="helm", category="tool",
                            installed=False, version_ok=False,
                            install_hint="install helm")
        present_kubectl = PrereqStatus(tool="kubectl", category="tool",
                                       installed=True, version_ok=True,
                                       path="/usr/bin/kubectl")
        # When we ask for only "kubectl", helm should remain missing after.
        with mock.patch.object(host_prep, "check_python_runtime",
                               return_value=PrereqStatus(
                                   tool="python", category="runtime",
                                   installed=True, version_ok=True,
                               )), \
             mock.patch.object(host_prep, "check_python_packages",
                               return_value=[]), \
             mock.patch.object(host_prep, "check_external_tools",
                               side_effect=[[kubectl, helm], [present_kubectl, helm]]), \
             mock.patch.object(host_prep, "_prompt_yes_no",
                               return_value="yes"), \
             mock.patch.object(host_prep, "install_external_tool",
                               return_value=True) as minstall:
            r = run_precheck(interactive=True, auto_install_tools=False,
                             only=["kubectl"])
        # only=kubectl: helm should still be missing.
        self.assertFalse(r.ready)
        # minstall should be called once for kubectl only.
        called_names = [c.kwargs.get("spec", c.args[0] if c.args else None).name
                        for c in minstall.call_args_list]
        self.assertEqual(called_names, ["kubectl"])


class TestJsonSerialization(unittest.TestCase):
    def test_result_to_json_round_trip(self) -> None:
        result = PrecheckResult(
            ready=True,
            statuses=[PrereqStatus(
                tool="kubectl", category="tool",
                installed=True, version_ok=True,
                detected_version="1.30.0", path="/usr/bin/kubectl",
            )],
            actions_taken=[],
            missing_actionable=[],
            platform=PlatformInfo(
                os="linux", arch="amd64", is_wsl=False,
                is_windows=False, is_macos=False, is_linux=True,
                distro_id="ubuntu", has_sudo=True, has_brew=False,
                has_choco=False, has_winget=False, has_apt=True,
                has_dnf=False, has_yum=False,
                in_container=False, in_ci=False,
            ),
        )
        text = result_to_json(result)
        # Must be valid JSON
        parsed = json.loads(text)
        self.assertTrue(parsed["ready"])
        self.assertEqual(parsed["statuses"][0]["tool"], "kubectl")
        self.assertEqual(parsed["platform"]["os"], "linux")


class TestVenvDetection(unittest.TestCase):
    def test_is_in_venv_returns_bool(self) -> None:
        self.assertIsInstance(is_in_venv(), bool)

    def test_detects_venv(self) -> None:
        with mock.patch.object(sys, "prefix", "/opt/venv"), \
                mock.patch.object(sys, "base_prefix", "/usr"):
            self.assertTrue(is_in_venv())

    def test_detects_system_python(self) -> None:
        with mock.patch.object(sys, "prefix", "/usr"), \
                mock.patch.object(sys, "base_prefix", "/usr"), \
                mock.patch.object(sys, "real_prefix", None, create=True):
            self.assertFalse(is_in_venv())


class TestWhichWithExtraPaths(unittest.TestCase):
    """``_which_with_extra_paths`` must look in user-local and vendor paths
    that ``shutil.which`` does not, because some installers (terragrunt,
    gcloud) put binaries in places the user's shell didn't get on $PATH
    yet."""

    def test_finds_in_user_local_bin(self) -> None:
        spec_name = "fake-tool-user-local"
        with mock.patch("shutil.which", return_value=None), \
             mock.patch("pathlib.Path.is_file", return_value=True), \
             mock.patch("os.access", return_value=True):
            found = host_prep._which_with_extra_paths(spec_name)
        self.assertIsNotNone(found)
        # The result must point inside ~/.local/bin (or one of the
        # other extra paths) — we don't care which one.
        self.assertTrue(found.endswith(spec_name) or found.endswith(spec_name + ".exe"))

    def test_prefers_path_over_extra(self) -> None:
        """If shutil.which finds it on $PATH, use that — don't fall
        through to the extra search paths."""
        with mock.patch("shutil.which", return_value="/usr/bin/real-tool"):
            found = host_prep._which_with_extra_paths("real-tool")
        self.assertEqual(found, "/usr/bin/real-tool")

    def test_returns_none_when_nowhere(self) -> None:
        with mock.patch("shutil.which", return_value=None), \
             mock.patch("pathlib.Path.is_file", return_value=False), \
             mock.patch("os.access", return_value=False):
            self.assertIsNone(host_prep._which_with_extra_paths("nothing-here"))

    def test_extend_path_for_current_process(self) -> None:
        """``_extend_path_for_current_process`` prepends without
        duplicating, and survives a missing PATH env var."""
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}, clear=False):
            host_prep._extend_path_for_current_process("/opt/x/bin")
            self.assertTrue(os.environ["PATH"].startswith("/opt/x/bin"))
            # Idempotent: calling again should not duplicate
            host_prep._extend_path_for_current_process("/opt/x/bin")
            self.assertEqual(
                os.environ["PATH"].count("/opt/x/bin"), 1,
                "directory was duplicated in PATH",
            )


class TestRunProbe(unittest.TestCase):
    def test_run_returns_completed_process_on_success(self) -> None:
        # _run uses subprocess.run with capture_output=True.
        fake = subprocess.CompletedProcess(args=["echo"], returncode=0,
                                           stdout="hello", stderr="")
        with mock.patch("subprocess.run", return_value=fake) as mrun:
            result = _run(["echo", "hello"])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "hello")
        mrun.assert_called_once()
        # Must have been called with capture_output=True and a finite timeout.
        kwargs = mrun.call_args.kwargs
        self.assertTrue(kwargs.get("capture_output"))
        self.assertIn("timeout", kwargs)

    def test_run_does_not_raise_on_timeout(self) -> None:
        with mock.patch("subprocess.run",
                        side_effect=subprocess.TimeoutExpired(cmd="x", timeout=1)):
            result = _run(["x"])
        self.assertEqual(result.returncode, -1)
        # TimeoutExpired's str() includes the wording "timed out".
        self.assertIn("timed out", result.stderr)


if __name__ == "__main__":
    unittest.main()

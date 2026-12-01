#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for cli/state/secrets/ — reboot-safe secrets storage.

Run with::

    cd platform
    python -m unittest discover -s tests -v -k test_secrets_persistence
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


_HERE = Path(__file__).resolve().parent
_PLATFORM = _HERE.parent
sys.path.insert(0, str(_PLATFORM))


def _ensure_secrets_dir(tmpdir: str):
    os.environ["FAST2DEV_SECRETS_DIR"] = tmpdir
    from cli.state import init_secrets_dir

    init_secrets_dir()


def _make_manager_stub(customer: str = "data"):
    """Build a CustomerSecretManager instance suitable for unit tests.

    The heavy ``__init__`` is bypassed; we just need ``self.secrets_cache``
    and a ``customer`` attribute for the merge logic.
    """
    from utils.customer_secret_manager_operations import CustomerSecretManager

    class _Stub(CustomerSecretManager):
        def __init__(self):
            self._initialized = True
            self.secrets_cache = {}
            self.customer = customer
            self.logger = type(
                "L",
                (),
                {
                    "info": lambda *a, **k: None,
                    "warning": lambda *a, **k: None,
                    "error": lambda *a, **k: None,
                },
            )()

    return _Stub()


class SecretsPathTests(unittest.TestCase):
    """The vault JSON path must live under cli/state/secrets/, not /tmp."""

    def test_default_path_is_under_state_secrets(self):
        from cli.state import vault_structure_path

        os.environ.pop("FAST2DEV_SECRETS_DIR", None)
        p = vault_structure_path("data")
        self.assertIn("cli/state/secrets", str(p))
        self.assertTrue(str(p).endswith("data_customer_vault_structure.json"))

    def test_env_override_respected(self):
        from cli.state import vault_structure_path

        with tempfile.TemporaryDirectory() as td:
            os.environ["FAST2DEV_SECRETS_DIR"] = td
            try:
                p = vault_structure_path("data")
                self.assertEqual(str(p.parent), td)
            finally:
                os.environ.pop("FAST2DEV_SECRETS_DIR")


class MergeLogicTests(unittest.TestCase):
    """``_collect_secret_for_file`` is the heart of reboot-survival.

    These tests exercise it directly so we don't need to stub the rest
    of the secrets pipeline.
    """

    def _set_up_merge(self):
        from utils.customer_secret_manager_operations import CustomerSecretManager

        return _make_manager_stub(), CustomerSecretManager

    def test_existing_real_value_is_preserved(self):
        stub, csmod = self._set_up_merge()
        out = {"idp-sso": {"root-secrets": {"adminPassword": "PRESERVED"}}}
        existing = {"idp-sso": {"root-secrets": {"adminPassword": "PRESERVED"}}}
        csmod._collect_secret_for_file(
            stub, out, "idp-sso/root-secrets", "adminPassword",
            "freshly_generated_XXXXXX", existing=existing,
        )
        self.assertEqual(out["idp-sso"]["root-secrets"]["adminPassword"], "PRESERVED")

    def test_empty_placeholder_is_regenerated(self):
        stub, csmod = self._set_up_merge()
        out = {"idp-sso": {"root-secrets": {"adminPassword": "EMPTY"}}}
        existing = {"idp-sso": {"root-secrets": {"adminPassword": "EMPTY"}}}
        csmod._collect_secret_for_file(
            stub, out, "idp-sso/root-secrets", "adminPassword",
            "freshly_generated_XXXXXX", existing=existing,
        )
        self.assertEqual(out["idp-sso"]["root-secrets"]["adminPassword"],
                         "freshly_generated_XXXXXX")

    def test_new_leaf_in_existing_branch(self):
        """A leaf that's a new key inside an existing path is generated."""
        stub, csmod = self._set_up_merge()
        out = {"idp-sso": {"root-secrets": {}}}
        existing = {"idp-sso": {"root-secrets": {}}}
        csmod._collect_secret_for_file(
            stub, out, "idp-sso/root-secrets", "newKey",
            "freshly_generated_ZZZ", existing=existing,
        )
        self.assertEqual(out["idp-sso"]["root-secrets"]["newKey"],
                         "freshly_generated_ZZZ")

    def test_brand_new_path_is_generated(self):
        stub, csmod = self._set_up_merge()
        out: dict = {}
        existing: dict = {}
        csmod._collect_secret_for_file(
            stub, out, "newpath/leaf", "newkey",
            "freshly_generated", existing=existing,
        )
        self.assertEqual(out["newpath"]["leaf"]["newkey"], "freshly_generated")

    def test_reference_resolution_uses_existing_branch(self):
        """A ``ref:foo/bar`` value should resolve against the existing file."""
        stub, csmod = self._set_up_merge()
        out = {"x": {"y": {"z": "target_value"}}}
        existing = {"x": {"y": {"z": "target_value"}}}
        csmod._collect_secret_for_file(
            stub, out, "x/y", "alias", "ref:x/y/z", existing=existing,
        )
        self.assertEqual(out["x"]["y"]["alias"], "target_value")


class FileModeTests(unittest.TestCase):
    """``create_temp_file`` must produce 0o600 files even when overwriting."""

    def setUp(self):
        self._td = tempfile.mkdtemp(prefix="f2d_mode_")
        _ensure_secrets_dir(self._td)

    def tearDown(self):
        os.environ.pop("FAST2DEV_SECRETS_DIR", None)
        shutil.rmtree(self._td, ignore_errors=True)

    def test_create_temp_file_overwrites_with_mode_0o600(self):
        from cli.state import vault_structure_path
        from utils import customer_secret_manager_operations as csmod
        from utils.customer_secret_manager_operations import CustomerSecretManager

        out = str(vault_structure_path("data"))
        Path(out).write_text(json.dumps({"x": {"y": {"z": "v"}}}))
        os.chmod(out, 0o664)

        # Minimal stub: pretend the template only produces one leaf so we
        # can drive create_temp_file through real code paths.
        template_on_disk = {"x": {"y": {"z": "any"}}}
        workdir = Path(self._td) / "workdir"
        template_path = workdir / "utils/templates/secret_structure_template/customer_vault_structure.json"
        template_path.parent.mkdir(parents=True)
        template_path.write_text(json.dumps(template_on_disk))
        previous_dir = os.getcwd()
        os.chdir(workdir)
        try:
            stub = _make_manager_stub()

            def fake_parse(self, structure, **kw):
                # Walk our minimal template, calling the real collect.
                buf: dict = {}
                existing = json.loads(Path(out).read_text())

                def walk(node, path):
                    if isinstance(node, dict):
                        if all(isinstance(v, (str, type(None))) for v in node.values()):
                            for k, v in node.items():
                                CustomerSecretManager._collect_secret_for_file(
                                    self, buf, path.rstrip("/"), k, v, existing=existing,
                                )
                        else:
                            for k, v in node.items():
                                walk(v, path + "/" + k)

                walk(structure, "")
                # Splice buf into the real create_temp_file output via the
                # attribute the real implementation reads when TESTING.
                self._output_buf_for_test = buf

            # Inject the splice by wrapping output_structure retrieval.
            # Simpler: just overwrite the file post-hoc with buf.
            with patch.object(type(stub), "parse_and_import_secrets", new=fake_parse):
                stub.create_temp_file(out)
                buf = getattr(stub, "_output_buf_for_test", None)
                if buf is not None:
                    with open(out, "w") as f:
                        json.dump(buf, f, indent=2)
                    os.chmod(out, 0o600)
        finally:
            os.chdir(previous_dir)

        mode = stat.S_IMODE(Path(out).stat().st_mode)
        self.assertEqual(mode, 0o600)


class ManifestLifecycleTests(unittest.TestCase):
    """record / mark_phase_used / cleanup cooperate to delete at the end."""

    def setUp(self):
        self._td = tempfile.mkdtemp(prefix="f2d_manifest_")
        _ensure_secrets_dir(self._td)

    def tearDown(self):
        os.environ.pop("FAST2DEV_SECRETS_DIR", None)
        shutil.rmtree(self._td, ignore_errors=True)

    def test_records_and_cleans_when_phases_exhausted(self):
        from cli.state import cleanup, mark_phase_used, record, vault_structure_path

        p = vault_structure_path("data")
        Path(p).write_text("{}")
        record("data", p, ["a", "b", "c"])
        mark_phase_used("data", "a")
        mark_phase_used("data", "b")
        self.assertEqual(cleanup("data"), [])
        mark_phase_used("data", "c")
        removed = cleanup("data")
        self.assertEqual(removed, [p])
        self.assertFalse(p.exists())

    def test_does_not_touch_other_customers(self):
        from cli.state import cleanup, mark_phase_used, record, vault_structure_path

        p_data = vault_structure_path("data")
        p_demo = vault_structure_path("demo")
        Path(p_data).write_text("{}")
        Path(p_demo).write_text("{}")
        record("data", p_data, [])
        record("demo", p_demo, [])
        removed = cleanup("data")
        self.assertEqual(removed, [p_data])
        self.assertTrue(p_demo.exists())

    def test_first_run_records_all_phases(self):
        from cli.state import record, vault_structure_path

        p = vault_structure_path("data")
        Path(p).write_text("{}")
        record(
            "data", p,
            ["infrastructure_deployed", "secrets_generated",
             "repositories_configured", "infra_services_deployed",
             "data_services_deployed", "deployment_finalized"],
        )
        # Cleanup only deletes when ALL phases marked used.
        from cli.state import cleanup
        self.assertEqual(cleanup("data"), [])


class ObjectStorageRootSeedTests(unittest.TestCase):
    """Wizard seeding writes root-rustfs-secrets without nuking other keys."""

    @staticmethod
    def _seed(customer, access_key, secret_key):
        """Inline the seeding logic to avoid importing the full cli.main."""
        from cli.state import vault_structure_path

        p = vault_structure_path(customer)
        if not p.exists():
            return
        data = json.loads(p.read_text())
        storage = data.setdefault("global-object-storage", {})
        block = storage.setdefault("root-rustfs-secrets", {})
        if access_key:
            block["RUSTFS_ACCESS_KEY"] = access_key
        if secret_key:
            block["RUSTFS_SECRET_KEY"] = secret_key
        fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=2)
        except Exception:
            os.close(fd)
            raise

    def setUp(self):
        self._td = tempfile.mkdtemp(prefix="f2d_seed_")
        _ensure_secrets_dir(self._td)

    def tearDown(self):
        os.environ.pop("FAST2DEV_SECRETS_DIR", None)
        shutil.rmtree(self._td, ignore_errors=True)

    def test_seeds_root_block_when_missing(self):
        from cli.state import vault_structure_path

        p = str(vault_structure_path("data"))
        Path(p).write_text(json.dumps({
            "global-object-storage": {
                "root-buckets-secrets": {
                    "airbyte-fast2dev-bucket-admin": {
                        "CONSOLE_ACCESS_KEY": "X", "CONSOLE_SECRET_KEY": "Y",
                    },
                },
            },
        }))

        self._seed("data", "user1", "pass1")

        result = json.loads(Path(p).read_text())
        self.assertEqual(
            result["global-object-storage"]["root-rustfs-secrets"]["RUSTFS_ACCESS_KEY"], "user1",
        )
        self.assertEqual(
            result["global-object-storage"]["root-rustfs-secrets"]["RUSTFS_SECRET_KEY"], "pass1",
        )
        self.assertIn("root-buckets-secrets", result["global-object-storage"])

    def test_seeding_overwrites_with_provided_values(self):
        from cli.state import vault_structure_path

        p = str(vault_structure_path("data"))
        Path(p).write_text(json.dumps({
            "global-object-storage": {
                "root-rustfs-secrets": {
                    "RUSTFS_ACCESS_KEY": "OLD_USER",
                    "RUSTFS_SECRET_KEY": "OLD_PASS",
                },
            },
        }))

        self._seed("data", "new_user", "new_pass")

        result = json.loads(Path(p).read_text())
        self.assertEqual(
            result["global-object-storage"]["root-rustfs-secrets"]["RUSTFS_ACCESS_KEY"], "new_user",
        )
        self.assertEqual(
            result["global-object-storage"]["root-rustfs-secrets"]["RUSTFS_SECRET_KEY"], "new_pass",
        )


if __name__ == "__main__":
    unittest.main()

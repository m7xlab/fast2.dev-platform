#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for ``cli.state.migrate_legacy_keys`` — one-shot rename shim.

Run with::

    cd platform
    python -m unittest discover -s tests -v -k test_state_migration
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path


_HERE = Path(__file__).resolve().parent
_PLATFORM = _HERE.parent
sys.path.insert(0, str(_PLATFORM))


class MigrateLegacyKeysTests(unittest.TestCase):
    """Cover the contract documented in the plan:

    1. Legacy keys rename on load (old → new).
    2. Idempotent when only new keys present.
    3. Both-keys-present → new wins, old left (no destructive merge).
    4. ``deployment_info`` preserved across rename.
    5. Missing ``data_services`` → no-op (no exception).
    6. Empty ``data_services: {}`` → no-op.
    """

    def setUp(self) -> None:
        from cli.state import migrate_legacy_keys

        self.migrate = migrate_legacy_keys

    # ---- 1: legacy keys rename on load --------------------------------- #
    def test_legacy_keys_renamed(self):
        state = {
            "deployed_services": {
                "infrastructure_services": {},
                "data_services": {
                    "9.0_data_governance": {"deployed": True, "deployment_info": {}},
                },
            }
        }
        self.migrate(state)
        ds = state["deployed_services"]["data_services"]
        self.assertIn("7.0_data_governance", ds)
        self.assertNotIn("9.0_data_governance", ds)

    # ---- 2: idempotent when only new keys present ---------------------- #
    def test_idempotent_when_new_keys_present(self):
        state = {
            "deployed_services": {
                "data_services": {
                    "7.0_data_governance": {"deployed": True},
                }
            }
        }
        before = json.dumps(state, sort_keys=True)
        self.migrate(state)
        after = json.dumps(state, sort_keys=True)
        self.assertEqual(before, after)

    # ---- 3: both keys present → new wins, old left --------------------- #
    def test_both_keys_present_new_wins_old_left(self):
        state = {
            "deployed_services": {
                "data_services": {
                    "9.0_data_governance": {"deployed": True, "deployment_info": {"v": "old"}},
                    "7.0_data_governance": {"deployed": True, "deployment_info": {"v": "new"}},
                }
            }
        }
        self.migrate(state)
        ds = state["deployed_services"]["data_services"]
        # New-key value is untouched; old-key value is left in place (no destructive merge).
        self.assertEqual(ds["7.0_data_governance"]["deployment_info"]["v"], "new")
        self.assertEqual(ds["9.0_data_governance"]["deployment_info"]["v"], "old")

    # ---- 4: deployment_info preserved ---------------------------------- #
    def test_preserves_deployment_info(self):
        payload = {
            "deployed": True,
            "deployed_at": "2026-01-01T00:00:00",
            "deployment_info": {"note": "carried over", "extra": 42},
        }
        state = {
            "deployed_services": {
                "data_services": {"9.0_data_governance": dict(payload)},
            }
        }
        self.migrate(state)
        moved = state["deployed_services"]["data_services"]["7.0_data_governance"]
        self.assertEqual(moved, payload)

    # ---- 5: missing data_services → no-op ------------------------------ #
    def test_no_op_when_data_services_missing(self):
        state = {"config": {}, "deployed_services": {"infrastructure_services": {}}}
        # Must not throw; must not modify.
        before = json.dumps(state, sort_keys=True)
        self.migrate(state)
        self.assertEqual(json.dumps(state, sort_keys=True), before)

    # ---- 6: empty data_services → no-op -------------------------------- #
    def test_no_op_when_data_services_empty(self):
        state = {"deployed_services": {"data_services": {}}}
        before = json.dumps(state, sort_keys=True)
        self.migrate(state)
        self.assertEqual(json.dumps(state, sort_keys=True), before)

    # ---- defensive: non-dict inputs ------------------------------------ #
    def test_non_dict_input_returns_unchanged(self):
        for bad in (None, [], "string", 42):
            self.assertEqual(self.migrate(bad), bad)


class LoadStateIntegrationTests(unittest.TestCase):
    """End-to-end: write a synthetic state file, load it, verify migration."""

    def setUp(self) -> None:
        self._tmp = tempfile.mkdtemp(prefix="fast2dev-state-migrate-")

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_load_state_migrates_legacy_keys(self):
        legacy = {
            "config": {"customer": "test"},
            "kubeconfig_path": None,
            "infrastructure_deployed": False,
            "secrets_generated": False,
            "repositories_configured": False,
            "infra_services_deployed": False,
            "data_services_deployed": True,
            "deployment_finalized": False,
            "deployed_services": {
                "infrastructure_services": {},
                "data_services": {
                    "9.0_data_governance": {"deployed": True, "deployed_at": "2026-01-01T00:00:00", "deployment_info": {"note": "old"}},
                },
            },
        }
        path = os.path.join(self._tmp, "state.json")
        with open(path, "w") as f:
            json.dump(legacy, f)

        from cli.state import DeploymentState
        s = DeploymentState()
        s.load_state(path)
        ds = s.deployed_services["data_services"]
        self.assertEqual(set(ds), {"7.0_data_governance"})
        for v in ds.values():
            self.assertEqual(v["deployment_info"]["note"], "old")
            self.assertEqual(v["deployed_at"], "2026-01-01T00:00:00")


if __name__ == "__main__":
    unittest.main()

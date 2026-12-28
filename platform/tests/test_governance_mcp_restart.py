import importlib.util
import subprocess
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "deployers" / "services" / "data_services" / "7.0_data_governance.py"
_spec = importlib.util.spec_from_file_location("governance_deployer_mcp", _PATH)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def _deployer(versions):
    d = mod.DataGovernanceDeployer.__new__(mod.DataGovernanceDeployer)
    d.namespace = "data-governance"
    calls = []

    def kubectl(*args, timeout=None):
        calls.append(args)
        if args[0] == "get":
            return subprocess.CompletedProcess(args, 0, stdout=versions.pop(0), stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    d._kubectl = kubectl
    return d, calls


@pytest.mark.parametrize("before,after,restarts", [
    ("100", "101", True),
    ("100", "100", False),
    ("", "101", False),
])
def test_mcp_restarts_only_when_script_changed(before, after, restarts):
    d, calls = _deployer([before, after])
    seen = d._mcp_script_version()
    d._restart_mcp_if_script_changed(seen)
    restart_calls = [c for c in calls if c[:2] == ("rollout", "restart")]
    assert bool(restart_calls) is restarts
    if restarts:
        assert restart_calls[0][3] == "data-governance-datahub-mcp"

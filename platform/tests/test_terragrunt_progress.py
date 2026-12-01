"""Phase 1 / destroy print one line per Terragrunt unit instead of staying silent."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from deployers.clouds.terragrunt_progress import run_with_progress

LINES = [
    {"level": "info", "msg": "The following units will be run, starting with dependencies and then their dependents:\n.\n╰── 01-a\n    ╰── 02-b"},
    {"level": "info", "working-dir": "01-a", "msg": "Initializing the backend...\n"},
    {"level": "stdout", "working-dir": "01-a", "msg": "\nApply complete! Resources: 1 added, 0 changed, 0 destroyed.\n"},
    {"level": "info", "working-dir": "02-b", "msg": "Initializing the backend...\n"},
    {"level": "error", "working-dir": "02-b", "msg": "Error: quota exceeded"},
]


def _fake(lines, code=0):
    body = "\n".join(json.dumps(line) for line in lines)
    return [sys.executable, "-c", f"import sys; print({body!r}); sys.exit({code})"]


def test_prints_unit_progress_and_errors():
    seen = []
    with pytest.raises(subprocess.CalledProcessError) as err:
        run_with_progress(_fake(LINES, code=1), echo=seen.append)
    assert seen == [
        "    2 units to run",
        "    [1/2] 01-a ...",
        "    ✓ 01-a (0m00s; 1 added, 0 changed, 0 destroyed)",
        "    [2/2] 02-b ...",
        "    ✗ 02-b: Error: quota exceeded",
    ]
    assert "quota exceeded" in err.value.output


def test_returns_full_output_on_success():
    seen = []
    result = run_with_progress(_fake(LINES[:3]), echo=seen.append)
    assert result.returncode == 0
    assert "Apply complete!" in result.stdout
    assert seen[-1].startswith("    ✓ 01-a")

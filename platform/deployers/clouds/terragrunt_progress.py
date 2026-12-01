"""Run `terragrunt ... --all` and print one progress line per unit.

Terragrunt runs with --log-format=json --log-level=info; every line carries the unit in
`working-dir`. The opening "will be run" message lists the units, and each unit ends with
"Apply complete!" or "Destroy complete!". Errors are printed as they arrive.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from typing import Callable

_DONE = re.compile(r"(?:Apply|Destroy) complete! Resources: ([^.\n]*)")
_TREE_UNIT = re.compile(r"[├╰└]──\s*(\S+)")


def run_with_progress(command: list[str], cwd: str | None = None, env: dict | None = None,
                      echo: Callable[[str], None] = print) -> subprocess.CompletedProcess:
    """Stream terragrunt output, echo per-unit progress, return the full output like subprocess.run."""
    proc = subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1)
    lines: list[str] = []
    units: list[str] = []
    started: dict[str, float] = {}
    finished: set[str] = set()
    assert proc.stdout is not None
    for raw in proc.stdout:
        lines.append(raw)
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        msg = str(entry.get("msg", ""))
        unit = entry.get("working-dir") or ""
        if not units and "will be run" in msg:
            units = _TREE_UNIT.findall(msg)
            if units:
                echo(f"    {len(units)} units to run")
            continue
        if unit and unit != "." and unit not in started:
            started[unit] = time.monotonic()
            echo(f"    [{len(started)}/{len(units) or '?'}] {unit} ...")
        done = _DONE.search(msg)
        if done and unit and unit not in finished:
            finished.add(unit)
            secs = int(time.monotonic() - started.get(unit, time.monotonic()))
            echo(f"    ✓ {unit} ({secs // 60}m{secs % 60:02d}s; {done.group(1)})")
        if entry.get("level") == "error":
            echo(f"    ✗ {unit or 'terragrunt'}: {msg.strip()[:400]}")
    code = proc.wait()
    output = "".join(lines)
    if code:
        raise subprocess.CalledProcessError(code, command, output=output, stderr="")
    return subprocess.CompletedProcess(command, code, stdout=output, stderr="")

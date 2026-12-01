"""
fast2.dev — Platform Deployment CLI (unified package)
=====================================================

This package is the single home for the fast2.dev deployment CLI.
It is split into focused modules:

- :mod:`cli.precheck`  — host readiness check (venv + Python pkgs + tools)
- :mod:`cli.main`      — Click command + the 6-phase deploy flow
- :mod:`cli.state`     — ``DeploymentState`` (load/save deployment progress)
- :mod:`cli.destroy`   — ``EnvironmentDestroyer`` and cleanup helpers
- :mod:`cli.wizard`    — interactive prompts (``collect_basic_config`` etc.)
- :mod:`cli.config`    — configuration file loaders
- :mod:`cli.logging`   — CLI logger setup
- :mod:`cli.fixers`    — kubeconfig and similar one-shot fixers
- :mod:`cli.exit_codes`— named exit-code constants

Public surface
--------------
The public surface of the package is intentionally small. Most users
only need::

    python cli.py                   # the bootstrap (preferred entrypoint)
    python -m cli                   # equivalent, runs the same Click command

Tests and tooling may import the submodules directly. Application
code should not.
"""

from __future__ import annotations

__all__ = [
    "main",
    "precheck",
    "state",
    "destroy",
    "wizard",
    "config",
    "logging",
    "fixers",
    "exit_codes",
]

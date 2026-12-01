"""
One-shot fixers for the CLI.

Each function in this module handles a single ``--fix-*`` style flag
that mutates an existing artifact on disk (e.g. a kubeconfig with
the wrong ``gke-gcloud-auth-plugin`` path).

Adding a new fixer
------------------
1. Add a function ``fix_<name>(...)`` here.
2. Wire it into :mod:`cli.main` (``deploy_environment``) under a new
   ``--fix-<name>`` Click option.
"""

from __future__ import annotations

from pathlib import Path

import click


def fix_kubeconfig(kubeconfig_path: str) -> int:
    """Fix the ``gke-gcloud-auth-plugin`` path inside a kubeconfig.

    Wraps :class:`utils.kubeconfig_fixer.KubeconfigFixer` and returns
    a process exit code:

    - 0 — kubeconfig found, fix attempted (succeeded or not)
    - 1 — kubeconfig file does not exist
    - 2 — KubeconfigFixer not importable (dependency missing)
    - 3 — fix_kubeconfig raised an unexpected exception
    """
    click.echo(f"🔧 Fixing kubeconfig file: {kubeconfig_path}")

    if not Path(kubeconfig_path).exists():
        click.echo(f"❌ Kubeconfig file not found: {kubeconfig_path}")
        return 1

    try:
        from utils.kubeconfig_fixer import KubeconfigFixer
    except ImportError:
        click.echo(
            "❌ Kubeconfig fixer not available. Please install required dependencies."
        )
        return 2

    try:
        fixer = KubeconfigFixer()
        if fixer.fix_kubeconfig(kubeconfig_path):
            click.echo("✅ Kubeconfig file fixed successfully")
            return 0
        click.echo("❌ Failed to fix kubeconfig file")
        return 0  # attempted, not catastrophic
    except Exception as e:
        click.echo(f"❌ Error fixing kubeconfig: {e}")
        return 3

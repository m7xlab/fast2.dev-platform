#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fast2.dev — Platform Deployment CLI (entry point / bootstrap)
=============================================================

This is a thin bootstrap. Its only job is to ensure the host is ready
to run the real CLI body (``cli_main.py``):

1. Re-exec into the project virtualenv if one exists or can be created
   (``platform/.venv``). Inside Docker/CI this is a no-op.
2. Run the host precheck to install any missing Python packages
   (Flask, click, questionary, google-cloud-*, ...) and to verify the
   required external tools (``kubectl``, ``gcloud``, ``terraform``,
   ``terragrunt``, ``helm``, ``git``, ``jq``, ``curl``, ``docker``).
3. Only then hand off to ``cli_main.py`` for the actual deployment.

This pattern lets us avoid importing heavy third-party packages (which
may not yet be installed) before the precheck has a chance to install
them.

Usage (unchanged)::

    python cli.py
    python cli.py --help
    python cli.py --config cli/deployment_configuration.yaml --non-interactive
    python cli.py --show-prereq-status

For the full CLI options, run ``python cli.py --help`` after the
precheck has completed.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Ensure platform/ is on sys.path so `from utils.host_prep import ...` works
# even when this script is invoked from another directory.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

# Initialize the CLI logging subsystem as the FIRST thing we do
# (before any heavy imports). The log file is OVERWRITTEN on every
# launch so each deployment starts with a clean transcript — easy to
# grep, easy to share for debugging. The bootstrap also re-execs into
# the project venv; the re-exec will re-import cli.py and re-init
# the logger, overwriting the file again — that's the intended
# behavior: one log per (re-)launch.
_log_verbose = "--verbose" in sys.argv or "-v" in sys.argv
try:
    from cli.logging import setup_cli_logger
    _logger = setup_cli_logger(verbose=_log_verbose)
    _logger.debug("bootstrap.py loaded (pre-venv)")
except Exception as _exc:
    # If logging itself fails (e.g. /tmp not writable) we keep going
    # without it rather than abort the whole CLI.
    print(f"[fast2dev] WARNING: could not initialize logger: {_exc}", file=sys.stderr)
    _logger = None


def _run_precheck_bootstrap() -> int:
    """Run the venv re-exec + host precheck. Returns the process exit code.

    Recognized flags (consumed here, NOT forwarded to ``cli_main``):
    - ``--skip-prereq-check``     bypass the precheck entirely
    - ``--auto-install-prereqs`` also auto-install external tools
    - ``--show-prereq-status``   print status table and exit
    - ``--json``                 (with --show-prereq-status) emit JSON

    - On the happy path the function re-execs via ``os.execv`` and
      therefore does not return; the venv'd process continues.
    - On a host that's ready, the precheck is a no-op (<100 ms) and
      we return 0 to proceed.
    - On an unfixable failure (e.g. Python is too old and the user
      declined to install), we print diagnostics and return 2.
    """
    args = sys.argv[1:]

    # --help / -h / --version never need a precheck; show help before
    # the precheck runs so users can see options without a working venv.
    if any(a in args for a in ("--help", "-h", "--version")):
        return 0

    if "--skip-prereq-check" in args:
        print("[fast2dev] --skip-prereq-check: bypassing host precheck.")
        return 0

    from cli.precheck import (
        PrecheckResult,
        maybe_reexec_in_venv,
        run_precheck,
    )

    # Step 1: re-exec into a venv. On the happy path this never returns.
    maybe_reexec_in_venv()

    # Step 2: precheck. This is fast on a prepared host; on a clean
    # host it installs missing Python packages automatically.
    interactive = sys.stdin.isatty() and os.environ.get("CI") != "true"
    auto_install_tools = "--auto-install-prereqs" in args
    result: PrecheckResult = run_precheck(
        interactive=interactive,
        auto_install_python=True,
        auto_install_tools=auto_install_tools,
    )

    # --show-prereq-status: report and exit (before any deploy work).
    if "--show-prereq-status" in args:
        from cli.precheck import _print_table, result_to_json
        if "--json" in args:
            print(result_to_json(result))
        else:
            _print_table(result)
        return 0 if result.ready else 1

    if not result.ready:
        print(
            "\n[fast2dev] ❌ Host is NOT ready. Install the items above, "
            "or re-run with --auto-install-prereqs.\n",
            file=sys.stderr,
        )
        if not interactive:
            # In non-interactive mode we cannot prompt; abort.
            return 2
        # In interactive mode, let the user decide whether to continue
        # anyway (the precheck already prompted for installs; if the
        # user declined, this is the safety net).
        try:
            ans = input("Continue with deployment anyway? [y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return 2
        if ans not in ("y", "yes"):
            return 2

    return 0


def _prog_name() -> str:
    """`f2dev <command>` when started by the f2dev launcher, else `cli.py`."""
    prog = os.environ.get("F2DEV_PROG")
    return f"{prog} {os.environ.get('F2DEV_COMMAND', 'install')}" if prog else "cli.py"


def _strip_bootstrap_flags(argv: list[str]) -> list[str]:
    """Remove bootstrap-consumed flags before forwarding to cli_main."""
    consumed = {"--skip-prereq-check", "--auto-install-prereqs",
                "--show-prereq-status", "--json",
                "--verbose", "-v"}
    return [a for a in argv if a not in consumed]


def main() -> int:
    args = sys.argv[1:]

    # --show-prereq-status: the bootstrap handles the actual report
    # (see _run_precheck_bootstrap), and we must NOT forward to
    # cli.main afterwards or it will try to run a deployment with
    # no real arguments and abort.
    show_prereq = "--show-prereq-status" in args

    rc = _run_precheck_bootstrap()
    if rc != 0:
        return rc
    if show_prereq:
        # Bootstrap already printed the table; do not forward.
        return 0

    # --help / --version: try to import cli_main; if its third-party
    # deps aren't installed yet, show a bootstrap-only help so the
    # user can still see what flags are available.
    if any(a in args for a in ("--help", "-h", "--version")):
        try:
            from cli.main import cli as _cli_main
            _cli_main.main(args=_strip_bootstrap_flags(args),
                           prog_name=_prog_name(), standalone_mode=False)
        except ImportError as exc:
            print(_bootstrap_help(args))
            print(
                f"\n[fast2dev] NOTE: the full help requires the precheck "
                f"to complete (one or more dependencies missing: {exc}).\n"
                f"Run without --help once to install everything, then --help "
                f"will show the full option list.",
                file=sys.stderr,
            )
            return 0
        return 0

    # Step 3: hand off to the real CLI body. We import it lazily so the
    # precheck has finished and all required Python packages are
    # available. We invoke its `cli()` Click command directly.
    from cli.main import cli as _cli_main
    forwarded = _strip_bootstrap_flags(args)
    try:
        _cli_main.main(args=forwarded, prog_name=_prog_name(), standalone_mode=False)
    except KeyboardInterrupt:
        print("\n⚠️  Interrupted. Run f2dev install to continue.")
        return 130
    except SystemExit as e:
        # Click raises SystemExit on --help / --version / parse errors.
        return int(e.code or 0)
    return 0


def _bootstrap_help(args: list[str]) -> str:
    """A minimal help text shown when cli_main can't be imported.

    Lists only the flags this bootstrap (cli.py) handles. The full
    help becomes available once the precheck has installed the
    required Python packages.
    """
    return (
        "fast2.dev Platform Deployment CLI (bootstrap mode)\n"
        "\n"
        "Bootstrap options (handled here, before the real CLI loads):\n"
        "  --skip-prereq-check       Bypass the host precheck entirely\n"
        "  --auto-install-prereqs    Auto-install missing Python packages\n"
        "                            AND external tools (no prompts)\n"
        "  --show-prereq-status      Print the host precheck status and\n"
        "                            exit (combine with --json for JSON)\n"
        "  --help, -h                Show this help (or the full help\n"
        "                            after the precheck has run once)\n"
        "  --version                 Show version\n"
        "\n"
        "Once the precheck has completed, the full CLI options (--config,\n"
        "--phase, --non-interactive, --destroy, --generate-only, ...) become\n"
        "available. Run `python cli.py` (no --help) once to bootstrap, then\n"
        "`python cli.py --help` to see them all.\n"
    )


if __name__ == "__main__":
    sys.exit(main())

"""
Named exit-code constants used across the CLI.

Centralizing these makes the deployment state machine self-documenting
and prevents typo-bugs (``sys.exit(1)`` vs ``sys.exit(2)`` everywhere).
"""

from __future__ import annotations

# 0 — every check passed; deployment succeeded (or --show-prereq-status
#     reported all green; or --help / --version was shown).
RC_OK = 0

# 1 — precheck ran but the host is missing tools the user declined to
#     install, or a probe (--show-prereq-status) reported a missing tool.
RC_PRECHECK_FAILED = 1

# 2 — precheck was skipped (non-interactive + missing tools + no
#     --auto-install-prereqs), or a hard requirement (e.g. Python 3.9+)
#     is missing and cannot be auto-fixed.
RC_NEEDS_USER_INPUT = 2

# 3 — a configuration file was malformed (YAML parse error, missing
#     required keys, etc.).
RC_BAD_CONFIG = 3

# 4 — the deployment itself failed at one of the six phases.
RC_DEPLOY_FAILED = 4

# 5 — a runtime error (uncaught exception, network failure, etc.).
#     The CLI logs a traceback and returns this code.
RC_RUNTIME_ERROR = 5

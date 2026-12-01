"""Allowlist of dbt commands accepted at the API boundary.

A malicious Airflow call (or any authenticated caller) can pass arbitrary flags
to dbt-core. Restricting the first token, plus a small set of safe flags, closes
the obvious `run-operation`, `debug` and shell-shaped vectors without breaking
the legitimate Airflow operator.

Anything dbt does not understand or that we have not opted into is rejected.
"""

from __future__ import annotations

from dbt_api_server.errors import InvalidCommandError

# Subcommands the API accepts as the first positional argument.
ALLOWED_SUBCOMMANDS: frozenset[str] = frozenset(
    {
        "build",
        "compile",
        "docs",
        "freshness",
        "ls",
        "parse",
        "run",
        "run-operation",
        "seed",
        "show",
        "snapshot",
        "source",
        "test",
    }
)

# Some subcommands have a single positional argument we accept as part
# of the well-formed command line:
#   run-operation <macro-name>   -- calls a macro
#   docs generate                -- generates docs
#   source freshness            -- runs source freshness
# `docs serve` would open a port and is rejected below.
# Anything past one is rejected so the rest of the line still has to
# be flag/value pairs.
SUBCOMMANDS_WITH_POSITIONAL: frozenset[str] = frozenset({"run-operation", "docs", "source"})

# When a subcommand has a positional, only these values are allowed.
ALLOWED_POSITIONAL_VALUES: dict[str, frozenset[str]] = {
    "docs": frozenset({"generate"}),
    "source": frozenset({"freshness"}),
}

# Whitelisted flags per subcommand. Keys are subcommand names; values are
# frozensets of flag names (the long form, with leading `--`).
# Flags with a value (e.g. `--select model_a`) are matched by name; their
# values are not constrained here. Pydantic does not parse argv, so this is
# simple string containment.
_ALLOWED_FLAGS: dict[str, frozenset[str]] = {
    "build": frozenset(
        {
            "--select",
            "--exclude",
            "--selector",
            "--defer",
            "--state",
            "--full-refresh",
            "--vars",
            "--threads",
            "--target",
            "--profile",
            "--project-dir",
            "--profiles-dir",
            "--resource-type",
            "--indirect-selection",
            "--log-level",
            "--log-level-file",
            "--log-format",
            "--log-path",
            "--debug",
            "--no-version-check",
            "--fail-fast",
        }
    ),
    "run": frozenset(
        {
            "--select",
            "--exclude",
            "--selector",
            "--defer",
            "--state",
            "--full-refresh",
            "--vars",
            "--threads",
            "--target",
            "--profile",
            "--project-dir",
            "--profiles-dir",
            "--log-level",
            "--log-level-file",
            "--log-format",
            "--log-path",
            "--debug",
            "--no-version-check",
            "--fail-fast",
            "--empty",
        }
    ),
    "test": frozenset(
        {
            "--select",
            "--exclude",
            "--selector",
            "--defer",
            "--state",
            "--vars",
            "--threads",
            "--target",
            "--profile",
            "--project-dir",
            "--profiles-dir",
            "--log-level",
            "--log-level-file",
            "--log-format",
            "--log-path",
            "--debug",
            "--no-version-check",
            "--fail-fast",
            "--indirect-selection",
        }
    ),
    "seed": frozenset(
        {
            "--select",
            "--exclude",
            "--selector",
            "--full-refresh",
            "--vars",
            "--threads",
            "--target",
            "--profile",
            "--project-dir",
            "--profiles-dir",
            "--log-level",
            "--log-level-file",
            "--log-format",
            "--log-path",
            "--debug",
            "--no-version-check",
        }
    ),
    "snapshot": frozenset(
        {
            "--select",
            "--exclude",
            "--selector",
            "--vars",
            "--threads",
            "--target",
            "--profile",
            "--project-dir",
            "--profiles-dir",
            "--log-level",
            "--log-level-file",
            "--log-format",
            "--log-path",
            "--debug",
            "--no-version-check",
        }
    ),
    "source": frozenset(
        {
            "freshness",
            "--select",
            "--exclude",
            "--selector",
            "--vars",
            "--threads",
            "--target",
            "--profile",
            "--project-dir",
            "--profiles-dir",
            "--log-level",
            "--log-level-file",
            "--log-format",
            "--log-path",
            "--debug",
            "--no-version-check",
        }
    ),
    "freshness": frozenset(
        {
            "--select",
            "--exclude",
            "--selector",
            "--vars",
            "--threads",
            "--target",
            "--profile",
            "--project-dir",
            "--profiles-dir",
            "--log-level",
            "--log-level-file",
            "--log-format",
            "--log-path",
            "--debug",
            "--no-version-check",
        }
    ),
    "show": frozenset(
        {
            "--select",
            "--exclude",
            "--selector",
            "--defer",
            "--state",
            "--vars",
            "--limit",
            "--threads",
            "--target",
            "--profile",
            "--project-dir",
            "--profiles-dir",
            "--log-level",
            "--log-level-file",
            "--log-format",
            "--log-path",
            "--debug",
            "--no-version-check",
            "--inline",
        }
    ),
    "compile": frozenset(
        {
            "--select",
            "--exclude",
            "--selector",
            "--defer",
            "--state",
            "--vars",
            "--threads",
            "--target",
            "--profile",
            "--project-dir",
            "--profiles-dir",
            "--log-level",
            "--log-level-file",
            "--log-format",
            "--log-path",
            "--debug",
            "--no-version-check",
            "--inline",
        }
    ),
    "run-operation": frozenset(
        {
            "--vars",
            "--threads",
            "--target",
            "--profile",
            "--project-dir",
            "--profiles-dir",
            "--log-level",
            "--log-level-file",
            "--log-format",
            "--log-path",
            "--debug",
            "--no-version-check",
        }
    ),
    "ls": frozenset(
        {
            "--select",
            "--exclude",
            "--selector",
            "--resource-type",
            "--output",
            "--output-keys",
            "--vars",
            "--target",
            "--profile",
            "--project-dir",
            "--profiles-dir",
            "--log-level",
            "--log-level-file",
            "--log-format",
            "--log-path",
            "--debug",
            "--no-version-check",
        }
    ),
    "parse": frozenset(
        {
            "--project-dir",
            "--profiles-dir",
            "--target",
            "--profile",
            "--log-level",
            "--log-level-file",
            "--log-format",
            "--log-path",
            "--debug",
            "--no-version-check",
        }
    ),
    "docs": frozenset(
        {
            "generate",
            "serve",
            "--select",
            "--exclude",
            "--selector",
            "--vars",
            "--target",
            "--profile",
            "--project-dir",
            "--profiles-dir",
            "--log-level",
            "--log-level-file",
            "--log-format",
            "--log-path",
            "--debug",
            "--no-version-check",
        }
    ),
}


def validate(command: list[str]) -> list[str]:
    """Reject malformed or disallowed command lines.

    Returns the command unchanged on success. Raises InvalidCommandError with
    a clear message otherwise, so the API can return 400 without a stacktrace.
    """
    if not command:
        raise InvalidCommandError("command is empty")

    subcommand = command[0]
    if subcommand not in ALLOWED_SUBCOMMANDS:
        raise InvalidCommandError(
            f"subcommand {subcommand!r} is not allowed",
            allowed=sorted(ALLOWED_SUBCOMMANDS),
        )

    allowed_flags = _ALLOWED_FLAGS.get(subcommand, frozenset())
    # Walk through arg/flag pairs. Flags may appear in either order, and a
    # value-accepting flag like `--select` is followed by its value, which we
    # pass through unchanged. Subcommands in SUBCOMMANDS_WITH_POSITIONAL
    # may have a single positional arg (macro name, sub-subcommand); any
    # more is rejected.
    has_positional = subcommand in SUBCOMMANDS_WITH_POSITIONAL
    allowed_positional_values = ALLOWED_POSITIONAL_VALUES.get(subcommand, frozenset())
    i = 1
    while i < len(command):
        token = command[i]
        if not token.startswith("-"):
            if has_positional:
                if allowed_positional_values and token not in allowed_positional_values:
                    raise InvalidCommandError(
                        f"positional {token!r} is not allowed for {subcommand!r}",
                        subcommand=subcommand,
                        allowed=sorted(allowed_positional_values),
                    )
                # Eat one positional arg, then no more allowed.
                has_positional = False
                i += 1
                continue
            raise InvalidCommandError(
                f"unexpected positional argument {token!r} in {subcommand} command",
                subcommand=subcommand,
            )
        if token not in allowed_flags:
            raise InvalidCommandError(
                f"flag {token!r} is not allowed for subcommand {subcommand!r}",
                subcommand=subcommand,
                allowed_flags=sorted(allowed_flags),
            )
        # Consume a value if the next token doesn't look like another flag.
        if i + 1 < len(command) and not command[i + 1].startswith("-"):
            i += 2
        else:
            i += 1

    return command

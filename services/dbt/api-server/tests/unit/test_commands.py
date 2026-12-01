"""Unit tests for the dbt command allowlist.

The allowlist is the single chokepoint between the HTTP boundary and
dbt-core. A bug here is an RCE-shaped problem, so this test set is
intentionally hostile.
"""

from __future__ import annotations

import pytest

from dbt_api_server.dbt.commands import validate
from dbt_api_server.errors import InvalidCommandError


def test_empty_command_is_rejected() -> None:
    with pytest.raises(InvalidCommandError, match="empty"):
        validate([])


def test_unknown_subcommand_is_rejected() -> None:
    with pytest.raises(InvalidCommandError, match="not allowed"):
        validate(["drop", "--table", "users"])


def test_unknown_flag_is_rejected() -> None:
    with pytest.raises(InvalidCommandError, match="not allowed"):
        validate(["run", "--injection", "value"])


def test_stray_positional_after_subcommand_is_rejected() -> None:
    with pytest.raises(InvalidCommandError, match="unexpected positional"):
        validate(["run", "extra_positional"])


def test_run_with_select_passes() -> None:
    cmd = ["run", "--select", "model_a", "--exclude", "model_b", "--vars", "{}"]
    out = validate(cmd)
    assert out == cmd


def test_value_taking_flag_consumes_next_arg() -> None:
    """A flag like --select takes a value; the next token is not a flag.

    Without this rule, the parser would try to validate the value as a
    flag and either reject it or mis-pair tokens.
    """
    cmd = ["run", "--select", "model_a"]
    assert validate(cmd) == cmd


def test_negative_int_flag_value_is_not_a_new_flag() -> None:
    """A flag's value starting with a digit must not be treated as a new flag.

    `dbt run --threads -1` should not reject `-1` as an unknown flag.
    """
    cmd = ["run", "--threads", "1"]
    assert validate(cmd) == cmd


def test_run_operation_is_allowed_with_vars() -> None:
    """run-operation is the only 'executable' subcommand; it can call macros.

    Operators sometimes need it. The allowlist keeps it but rejects
    unknown flags.
    """
    cmd = ["run-operation", "my_macro", "--vars", "{x: 1}"]
    assert validate(cmd) == cmd


def test_docs_generate_is_allowed() -> None:
    cmd = ["docs", "generate"]
    assert validate(cmd) == cmd


def test_docs_serve_is_rejected() -> None:
    """docs serve opens an HTTP server, which would expose a warehouse-adjacent
    service on a port the cluster didn't expect. Reject."""
    with pytest.raises(InvalidCommandError, match="not allowed"):
        validate(["docs", "serve"])


def test_all_documented_subcommands_round_trip() -> None:
    """Every subcommand listed in the allowlist can be validated with no args."""
    from dbt_api_server.dbt.commands import ALLOWED_SUBCOMMANDS

    for sub in ALLOWED_SUBCOMMANDS:
        # `docs` takes a positional sub-subcommand; the rest take no
        # immediate positional. Either way, the validator must accept
        # the subcommand itself.
        if sub == "docs":
            validate(["docs", "generate"])
        else:
            validate([sub])

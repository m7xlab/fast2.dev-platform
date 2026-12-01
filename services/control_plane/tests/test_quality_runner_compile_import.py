"""Regression: ``QualityRunner._run_blocking`` used to import the dbt
``compile`` function and then call ``.compile(...)`` on it, producing::

    AttributeError: "'function' object has no attribute 'compile'"

… which surfaced in the SPA as the ``Last run error`` banner and 500'd
the ``/api/f2dq/projects/{name}/regenerate`` endpoint.

The fix was to import the *function* (not the re-exported name on the
parent package) and call it directly. This test asserts the import
shape used inside the runner still resolves to something callable,
so a future refactor can't silently re-introduce the shadowing bug.
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


def test_runner_compile_import_is_callable() -> None:
    """The exact import the runner uses must resolve to a callable,
    and the call signature must accept ``(name, project_root=...)``.

    We don't actually run dbt — the test only guards the import shape
    so a future refactor can't silently re-bind the name to the
    module (which would re-introduce ``<module>.compile`` AttributeError).
    """
    # Reload the module fresh so a stale module-level import from a
    # previous test can't mask the bug.
    for mod in ("app.dbt_engine.compile", "app.dbt_engine"):
        sys.modules.pop(mod, None)
    compile_module = importlib.import_module("app.dbt_engine.compile")
    compile_fn = compile_module.compile

    # Must be a plain function — not the module itself.
    assert callable(compile_fn)
    import inspect

    sig = inspect.signature(compile_fn)
    # The canonical signature is ``(name, *, project_root=None, ...)``.
    # We only need the first positional-or-keyword ``name`` to exist
    # and accept a string. This is the contract the runner relies on.
    assert "name" in sig.parameters
    assert (
        sig.parameters["name"].annotation is str
        or sig.parameters["name"].annotation == "str"
        or sig.parameters["name"].annotation == inspect.Parameter.empty
    )


def test_app_dbt_engine_compile_attribute_does_not_shadow_module() -> None:
    """``from app.dbt_engine import compile`` resolves to the *function*
    (the runner used this name and called ``.compile(...)`` on it, which
    is the bug). This test pins the behaviour: importing
    ``app.dbt_engine.compile`` should give the function — not the
    submodule — because the package's ``__init__`` does
    ``from .compile import compile``.

    If a future refactor changes the package's ``__init__`` to expose
    the submodule (instead of the function) under the name ``compile``,
    the runner's old ``from app.dbt_engine import compile as _x`` +
    ``_x.compile(...)`` pattern would start working — but the cleanest
    fix is to import the function explicitly (which the runner now
    does). The test asserts the *current* contract is honoured so
    callers can rely on it.
    """
    importlib.import_module("app.dbt_engine")
    from app.dbt_engine import compile as exported

    # The package re-exports the function, so ``exported`` is a
    # callable (not the module).
    import inspect

    assert callable(exported)
    assert not inspect.ismodule(exported)

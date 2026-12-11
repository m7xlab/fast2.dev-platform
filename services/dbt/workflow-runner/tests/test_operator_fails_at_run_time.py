"""Warehouse problems surface when a task runs, never while the DAG loads."""
import ast
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "fast2dev_dbt_runner" / "bash_operator" / "dbt_operator.py"


def _method(cls_name: str, name: str) -> ast.FunctionDef:
    tree = ast.parse(SOURCE.read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls_name)
    return next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == name)


def _calls(fn: ast.FunctionDef) -> set[str]:
    return {n.func.attr for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}


def test_operator_constructor_does_not_build_the_hook():
    assert "create_hook" not in _calls(_method("DbtBaseOperator", "__init__"))


def test_every_operator_builds_the_hook_in_execute():
    tree = ast.parse(SOURCE.read_text())
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef) and n.name != "DbtBaseOperator"):
        execute = next((n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "execute"), None)
        if execute is not None:
            assert "create_hook" in _calls(execute), cls.name

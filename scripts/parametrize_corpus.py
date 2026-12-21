"""Mine ``@pytest.mark.parametrize`` tables into a differential corpus.

Every parametrized row ``(input, expected)`` is a ground witness: the test
already asserts ``f(input) == expected`` against the shipped implementation.
This script extracts those witnesses per repository function so they can
feed (a) differential checks of a testme-extracted pure kernel and
(b) candidate ``ensures`` clauses for laws.

Rows are only recorded when the arguments and the expectation are fully
literal after substituting the parameters; symbolic rows are counted and
skipped. The parametrize payload may be a literal or a module-level
constant holding a literal.

Usage::

    python scripts/parametrize_corpus.py [--output tests/corpus/parametrize_corpus.json]
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = REPO_ROOT / "tests"
DEFAULT_OUTPUT = TESTS_DIR / "corpus" / "parametrize_corpus.json"


def _literal(node: ast.expr, constants: dict[str, ast.expr]) -> Any:
    """Evaluate one expression as a literal, resolving module constants once.

    Args:
        node: Expression to evaluate.
        constants: Module-level names whose value is a literal.

    Returns:
        The literal value.

    Raises:
        ValueError: When the expression is not a literal.
    """
    if isinstance(node, ast.Name) and node.id in constants:
        return _literal(constants[node.id], {})
    return ast.literal_eval(node)


def _module_constants(tree: ast.Module) -> dict[str, ast.expr]:
    """Map top-level names assigned from a literal expression to that value.

    Args:
        tree: Parsed test module.

    Returns:
        Name-to-expression table for literal constants.
    """
    table: dict[str, ast.expr] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target = node.targets[0]
            value = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            target = node.target
            value = node.value
        else:
            continue
        try:
            ast.literal_eval(value)
        except (ValueError, SyntaxError):
            continue
        table[target.id] = value
    return table


def _parametrize_rows(fn: ast.FunctionDef, constants: dict[str, ast.expr]) -> list[dict[str, Any]]:
    """Expand every ``parametrize`` decorator of one test into row dictionaries.

    Args:
        fn: Test function.
        constants: Module-level literal constants for name payloads.

    Returns:
        One dictionary per combined row, mapping parameter name to value.
    """
    rows: list[dict[str, Any]] = [{}]
    for decorator in fn.decorator_list:
        if not (
            isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Attribute)
            and decorator.func.attr == "parametrize"
            and len(decorator.args) >= 2
        ):
            continue
        names_node, values_node = decorator.args[0], decorator.args[1]
        try:
            names = [name.strip() for name in _literal(names_node, constants).split(",")]
            values = _literal(values_node, constants)
        except (ValueError, AttributeError):
            continue
        expanded: list[dict[str, Any]] = []
        for row in values:
            if not isinstance(row, (list, tuple)):
                row = (row,)
            if len(row) != len(names):
                continue
            expanded.append(dict(zip(names, row, strict=True)))
        rows = [{**base, **row} for base in rows for row in expanded]
    return rows


def _substitute(
    node: ast.expr,
    bindings: dict[str, Any],
    constants: dict[str, ast.expr] | None = None,
) -> Any:
    """Evaluate an expression after substituting literal parameter values.

    Args:
        node: Expression to evaluate.
        bindings: Parameter name to literal value.
        constants: Module-level literal constants, overridden by bindings.

    Returns:
        The literal result.

    Raises:
        ValueError: When the expression is not fully literal.
    """
    table = dict(constants or {})
    table.update({name: ast.Constant(value=value) for name, value in bindings.items()})
    return _literal(node, table)


def _repo_functions(tree: ast.Module) -> dict[str, str]:
    """Map imported names of this test module to their qualified origin.

    Args:
        tree: Parsed test module.

    Returns:
        Local name to ``module.attribute`` string.
    """
    table: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                table[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return table


def _call_args(
    value: ast.expr,
    bindings: dict[str, Any],
    constants: dict[str, ast.expr],
    repo: dict[str, str],
) -> tuple[str, list[Any]] | None:
    """Resolve a repo call with fully literal arguments.

    Args:
        value: Candidate expression.
        bindings: Parameter name to literal value.
        constants: Module-level literal constants.
        repo: Imported repository functions of the module.

    Returns:
        ``(qualified function, args)`` or None when not a literal repo call.
    """
    if not (isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id in repo):
        return None
    try:
        return repo[value.func.id], [_substitute(arg, bindings, constants) for arg in value.args]
    except (ValueError, SyntaxError):
        return None


def _resolve_side(
    node: ast.expr,
    env: dict[str, tuple[str, list[Any]]],
    bindings: dict[str, Any],
    constants: dict[str, ast.expr],
    repo: dict[str, str],
) -> tuple[str, list[Any], list[Any]] | None:
    """Resolve one comparison side to a repo call plus an index path.

    Args:
        node: Comparison operand.
        env: Single-assignment locals mapped to their originating call.
        bindings: Parameter name to literal value.
        constants: Module-level literal constants.
        repo: Imported repository functions of the module.

    Returns:
        ``(function, args, path)`` or None.
    """
    path: list[Any] = []
    while isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        path.insert(0, node.slice.value)
        node = node.value
    if isinstance(node, ast.Name) and node.id in env:
        function, args = env[node.id]
        return function, args, path
    resolved = _call_args(node, bindings, constants, repo)
    if resolved is not None:
        return resolved[0], resolved[1], path
    return None


def _guard_verdict(test: ast.expr, bindings: dict[str, Any]) -> bool | None:
    """Evaluate an ``if`` condition for one parametrized row.

    Args:
        test: Condition expression.
        bindings: Parameter name to literal value.

    Returns:
        True/False when the condition is decidable from the row, else None.
    """
    names = [node for node in ast.walk(test) if isinstance(node, ast.Name)]
    if any(node.id not in bindings for node in names):
        return None
    try:
        expression = eval(  # noqa: S307 - sandboxed AST expression with empty builtins
            compile(ast.Expression(body=_replace_names(test, bindings)), "<guard>", "eval"),
            {"__builtins__": {}},
        )
    except Exception:
        return None
    return expression if isinstance(expression, bool) else None


def _replace_names(node: ast.expr, bindings: dict[str, Any]) -> ast.expr:
    """Substitute bound parameter names by their literal values.

    Args:
        node: Expression to rewrite (a fresh copy is produced).
        bindings: Parameter name to literal value.

    Returns:
        Rewritten expression.
    """
    import copy

    clone = copy.deepcopy(node)
    for parent in ast.walk(clone):
        for field, value in ast.iter_fields(parent):
            if isinstance(value, ast.Name) and value.id in bindings:
                setattr(parent, field, ast.copy_location(ast.Constant(value=bindings[value.id]), value))
            elif isinstance(value, list):
                for index, item in enumerate(value):
                    if isinstance(item, ast.Name) and item.id in bindings:
                        value[index] = ast.copy_location(ast.Constant(value=bindings[item.id]), item)
    return clone


def _assert_witnesses(
    fn: ast.FunctionDef,
    bindings: dict[str, Any],
    repo: dict[str, str],
    constants: dict[str, ast.expr],
) -> list[dict[str, Any]]:
    """Extract witnesses for one parametrized row, honoring ``if`` guards.

    Tracks single-assignment locals (``result = f(x)``) so the common
    ``assert result == expected`` shape mines too, and only descends the
    branch an ``if`` selects for the row.

    Args:
        fn: Test function.
        bindings: Parameter name to literal value.
        repo: Imported repository functions of the module.
        constants: Module-level literal constants.

    Returns:
        Witness dictionaries with function, args, path and expected value.
    """
    witnesses: list[dict[str, Any]] = []
    env: dict[str, tuple[str, list[Any]]] = {}
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            resolved = _call_args(node.value, bindings, constants, repo)
            if resolved is not None:
                env[node.targets[0].id] = resolved

    def visit(stmts: list[ast.stmt]) -> None:
        for stmt in stmts:
            if isinstance(stmt, ast.If):
                verdict = _guard_verdict(stmt.test, bindings)
                if verdict is not False:
                    visit(stmt.body)
                if verdict is not True:
                    visit(stmt.orelse)
            elif isinstance(stmt, (ast.For, ast.While)):
                visit(stmt.body)
                visit(stmt.orelse)
            elif isinstance(stmt, ast.With):
                visit(stmt.body)
            elif isinstance(stmt, ast.Try):
                visit(stmt.body)
                for handler in stmt.handlers:
                    visit(handler.body)
                visit(stmt.orelse)
                visit(stmt.finalbody)
            elif isinstance(stmt, ast.Assert):
                record(stmt)

    def record(stmt: ast.Assert) -> None:
        expected_node: ast.expr | None = None
        resolved: tuple[str, list[Any]] | None = None
        path: list[Any] = []
        if isinstance(stmt.test, ast.Compare):
            comparison = stmt.test
            if len(comparison.ops) != 1 or not isinstance(comparison.ops[0], (ast.Eq, ast.Is)):
                return
            left, right = comparison.left, comparison.comparators[0]
            for call_node, other in ((left, right), (right, left)):
                candidate = _resolve_side(call_node, env, bindings, constants, repo)
                if candidate is not None:
                    function, args, path = candidate
                    resolved, expected_node = (function, args), other
                    break
        elif isinstance(stmt.test, ast.Call):
            expected_node = ast.Constant(value=True)
            resolved = _call_args(stmt.test, bindings, constants, repo)
        if resolved is None or expected_node is None:
            return
        try:
            expected = _substitute(expected_node, bindings, constants)
        except (ValueError, SyntaxError):
            return
        witnesses.append(
            {
                "function": resolved[0],
                "args": resolved[1],
                "path": path,
                "expected": expected,
                "test": fn.name,
            }
        )

    visit(fn.body)
    return witnesses


def mine(tests_dir: Path = TESTS_DIR) -> dict[str, Any]:
    """Scan a test suite and group parametrized witnesses per function.

    Args:
        tests_dir: Directory holding ``test_*.py`` files.

    Returns:
        Report with per-function deduplicated witnesses and global counts.
    """
    corpus: dict[str, list[dict[str, Any]]] = {}
    stats = {"files": 0, "parametrized_tests": 0, "rows": 0, "witnesses": 0, "symbolic_rows": 0}
    for path in sorted(tests_dir.glob("test_*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        stats["files"] += 1
        constants = _module_constants(tree)
        repo = _repo_functions(tree)
        for fn in [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")]:
            if not any(
                isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.func.attr == "parametrize"
                for dec in fn.decorator_list
            ):
                continue
            stats["parametrized_tests"] += 1
            for bindings in _parametrize_rows(fn, constants):
                stats["rows"] += 1
                found = _assert_witnesses(fn, bindings, repo, constants)
                if not found:
                    stats["symbolic_rows"] += 1
                for witness in found:
                    bucket = corpus.setdefault(witness["function"], [])
                    key = (witness["args"], witness["path"], witness["expected"])
                    if not any((entry["args"], entry["path"], entry["expected"]) == key for entry in bucket):
                        bucket.append(
                            {
                                "args": witness["args"],
                                "path": witness["path"],
                                "expected": witness["expected"],
                                "test": witness["test"],
                            }
                        )
                        stats["witnesses"] += 1
    return {
        "schema": "lazyown.parametrize_corpus/v1",
        "stats": stats,
        "functions": dict(sorted(corpus.items())),
    }


def main() -> int:
    """Write the mined corpus and print a summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--tests", type=Path, default=TESTS_DIR)
    options = parser.parse_args()
    report = mine(options.tests)
    options.output.parent.mkdir(parents=True, exist_ok=True)
    options.output.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    stats = report["stats"]
    print(
        f"{stats['witnesses']} witnesses from {stats['rows']} rows "
        f"({stats['symbolic_rows']} symbolic skipped) over {len(report['functions'])} functions -> {options.output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

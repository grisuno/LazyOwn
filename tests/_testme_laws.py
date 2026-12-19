"""Shared helpers to write testme laws over real LazyOwn module source.

A law extracts the verbatim source of the function under test from its
module and hands it to the testme kernel, so the property is checked
against the shipped implementation instead of a copy. Laws only run under
``pytest --testme`` with ``testme-lean`` installed (Python 3.13+).
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
VERIFY_ENV = "TESTME_VERIFY"


def module_slice(module_path: str, *function_names: str) -> str:
    """Return the verbatim source of the named top-level functions.

    Args:
        module_path: Repository-relative path of the module.
        *function_names: Functions to include, callees before callers.

    Returns:
        Source text made only of the selected functions.

    Raises:
        AssertionError: When the module or one of the functions is missing.
    """
    path = REPO_ROOT / module_path
    assert path.is_file(), f"missing module: {module_path}"
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    tree = ast.parse(text)
    table = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    constants = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            constants[node.targets[0].id] = node
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            constants[node.target.id] = node
    missing = [name for name in function_names if name not in table and name not in constants]
    assert not missing, f"{module_path} does not define {missing}"
    selected = list(function_names)
    pending = [
        child.id
        for name in function_names if name in table
        for child in ast.walk(table[name])
        if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load) and child.id in constants
    ]
    while pending:
        constant = pending.pop()
        if constant in selected:
            continue
        selected.append(constant)
        for child in ast.walk(constants[constant]):
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load) and child.id in constants:
                pending.append(child.id)
    ordered = sorted((constants[name] for name in selected if name in constants), key=lambda node: node.lineno)
    ordered += [table[name] for name in selected if name in table]
    chunks = ["".join(lines[node.lineno - 1:node.end_lineno]) for node in ordered]
    return "\n\n".join(chunk.rstrip("\n") for chunk in chunks) + "\n"


def check_law(
    name: str,
    requires: str,
    ensures: str,
    proof: str,
    source: str,
    params: tuple[str, ...] = (),
) -> None:
    """Verify one law against the real module source with the Lean kernel.

    Args:
        name: Law identifier, unique per test session.
        requires: Hypothesis expression over the law parameters.
        ensures: Goal expression over the law parameters.
        proof: Lean tactic proof of ``requires -> ensures``.
        source: Module source slice returned by :func:`module_slice`.
        params: Universally quantified variables of the law.

    Raises:
        AssertionError: When the kernel cannot verify the law.
    """
    api = pytest.importorskip("testme.api", reason="testme-lean is not installed")
    if os.environ.get(VERIFY_ENV) != "1":
        pytest.skip("run with pytest --testme")
    law = api.Law(name=name, requires=requires, ensures=ensures, proof=proof, params=tuple(params))
    result = api.verify(law, proof=proof, source=source)
    assert result.ok, str(result.to_json())

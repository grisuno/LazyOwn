"""Layering contract: low-level packages never import the shell or C2 app."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_IN_CORE = ("modules", "cli", "lazyc2", "lazyown")
FORBIDDEN_IN_MODULES = ("cli", "lazyc2", "lazyown")


def _imported_roots(path: Path, *, top_level: bool = False) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    roots: set[str] = set()

    def _visit(nodes: list[ast.stmt]) -> None:
        for node in nodes:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    roots.add(alias.name.split(".", 1)[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots.add(node.module.split(".", 1)[0])
            elif not top_level and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                _visit(node.body)

    _visit(tree.body)
    if not top_level:
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    roots.add(alias.name.split(".", 1)[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots.add(node.module.split(".", 1)[0])
    return roots


def test_core_does_not_import_upper_layers() -> None:
    violations = []
    for path in (ROOT / "core").rglob("*.py"):
        bad = _imported_roots(path) & set(FORBIDDEN_IN_CORE)
        if bad:
            violations.append((path.relative_to(ROOT), sorted(bad)))
    assert violations == []


def test_modules_do_not_import_cli_or_c2_monoliths() -> None:
    violations = []
    for path in (ROOT / "modules").rglob("*.py"):
        bad = _imported_roots(path, top_level=True) & set(FORBIDDEN_IN_MODULES)
        if bad:
            violations.append((path.relative_to(ROOT), sorted(bad)))
    assert violations == []

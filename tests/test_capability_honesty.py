"""Invariants for C2 surfaces and capability claims."""

from __future__ import annotations

import ast
from pathlib import Path

from core.claims import check_matrix_contract, check_matrix_paths, find_unbacked_claims

ROOT = Path(__file__).resolve().parent.parent


def _decorator_names(node: ast.FunctionDef) -> set[str]:
    names: set[str] = set()
    for decorator in node.decorator_list:
        if isinstance(decorator, ast.Name):
            names.add(decorator.id)
        elif isinstance(decorator, ast.Attribute):
            names.add(decorator.attr)
    return names


def _socket_handlers(path: Path) -> list[ast.FunctionDef]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    handlers = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        for decorator in node.decorator_list:
            if (
                isinstance(decorator, ast.Call)
                and isinstance(decorator.func, ast.Attribute)
                and decorator.func.attr == "on"
            ):
                handlers.append(node)
                break
    return handlers


class TestSocketInvariants:
    def test_every_socket_handler_requires_login_and_mfa(self):
        handlers = _socket_handlers(ROOT / "lazyc2/terminal/glue.py")
        assert handlers, "expected socket handlers in the terminal glue"
        for handler in handlers:
            names = _decorator_names(handler)
            assert "login_required" in names, handler.name
            if not handler.name.endswith("disconnect"):
                assert "require_mfa_socket" in names, handler.name


class TestConfigRouteInvariant:
    def test_config_json_requires_authentication(self):
        tree = ast.parse((ROOT / "lazyc2.py").read_text(encoding="utf-8"))
        target = next(
            node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "get_config"
        )
        assert "requires_auth_or_session" in _decorator_names(target)


class TestCapabilityClaims:
    def test_readme_has_no_unbacked_superlative(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        assert find_unbacked_claims(text) == []

    def test_comparison_has_no_unbacked_superlative(self):
        text = (ROOT / "COMPARISON.md").read_text(encoding="utf-8")
        assert find_unbacked_claims(text) == []

    def test_matrix_paths_exist(self):
        text = (ROOT / "docs/capability-matrix.md").read_text(encoding="utf-8")
        assert check_matrix_paths(text, lambda path: (ROOT / path).exists()) == []

    def test_native_capabilities_have_detection(self):
        text = (ROOT / "docs/capability-matrix.md").read_text(encoding="utf-8")
        assert check_matrix_contract(text, lambda path: (ROOT / path).exists()) == []

    def test_contract_flags_native_without_detection(self):
        text = (
            "| Capability | State | Implementation | Test | Detection |\n"
            "|---|---|---|---|---|\n"
            "| Thing | native | `x.py` | `t.py` | none |\n"
        )
        rows = check_matrix_contract(text, lambda path: True)
        assert rows and rows[0]["capability"] == "Thing"

    def test_lint_flags_a_bare_claim(self):
        rows = find_unbacked_claims("We are the first C2 that does this.")
        assert rows and rows[0]["claim"].lower() == "the first"

    def test_lint_accepts_linked_evidence(self):
        assert find_unbacked_claims("We are the first C2 that does this ([proof](docs/x.md)).") == []

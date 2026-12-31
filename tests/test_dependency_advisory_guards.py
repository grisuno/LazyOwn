"""Regression guards for unpatched dependency advisories.

The vulnerable code paths (Pillow ImageMath division/modulo and Bleach
linkify email scanning) are not used by LazyOwn. These tests fail if a
future change imports or calls those APIs, or if HTML sanitization stops
bounding its input before reaching bleach.
"""

from __future__ import annotations

import ast
from pathlib import Path

from lazyc2.security.constants import MAX_HTML_SANITIZE_LENGTH
from lazyc2.security.html_sanitizer import sanitize_html

_ROOT = Path(__file__).resolve().parent.parent
_PRODUCTION_DIRS = ("lazyc2", "modules", "core", "cli", "skills", "sdk")


def _production_sources() -> list[Path]:
    paths: list[Path] = []
    for directory in _PRODUCTION_DIRS:
        base = _ROOT / directory
        if base.is_dir():
            paths.extend(base.rglob("*.py"))
    return sorted(paths)


def test_no_imagemath_usage_in_production() -> None:
    offenders: list[str] = []
    for path in _production_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "PIL":
                if any(alias.name == "ImageMath" for alias in node.names):
                    offenders.append(str(path))
            if isinstance(node, ast.Name) and node.id == "ImageMath":
                offenders.append(str(path))
            if isinstance(node, ast.Attribute) and node.attr == "ImageMath":
                offenders.append(str(path))
    assert not offenders, f"ImageMath usage reintroduced: {sorted(set(offenders))}"


def test_no_bleach_linkify_or_email_parsing_in_production() -> None:
    offenders: list[str] = []
    banned_attrs = {"linkify", "Linker", "parse_email"}
    for path in _production_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in banned_attrs:
                offenders.append(f"{path}:{getattr(node, 'lineno', 0)}:{node.attr}")
            if isinstance(node, ast.Name) and node.id in banned_attrs:
                offenders.append(f"{path}:{getattr(node, 'lineno', 0)}:{node.id}")
    assert not offenders, f"bleach linkify path reintroduced: {offenders}"


def test_sanitize_html_bounds_input_before_bleach() -> None:
    payload = "<p>" + ("a" * (MAX_HTML_SANITIZE_LENGTH * 2)) + "</p>"
    cleaned = sanitize_html(payload)
    assert len(cleaned) < len(payload)
    assert len(cleaned) <= MAX_HTML_SANITIZE_LENGTH + 64

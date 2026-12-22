"""Small JSON value predicates shared by rule and event evaluators."""

from __future__ import annotations

from typing import Any


def scalar_present(value: Any) -> bool:
    """Return whether one JSON value is a present scalar.

    A non-empty string counts when stripped text remains; booleans and numbers
    count unconditionally; a one-element list delegates to its item. Every
    other shape is absent.

    Args:
        value: Decoded JSON value to inspect.

    Returns:
        True when the value carries a present scalar.
    """
    if isinstance(value, str):
        return value.strip() != ""
    if isinstance(value, (bool, int, float)):
        return True
    if isinstance(value, list):
        return len(value) == 1 and scalar_present(value[0])
    return False


__all__ = ["scalar_present"]

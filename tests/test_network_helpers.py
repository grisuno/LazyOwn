"""Contracts for shared network address helpers."""

from __future__ import annotations

import pytest

from core.network import is_unspecified_bind


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("", True),
        ("   ", True),
        ("*", True),
        ("0.0.0.0", True),
        ("::", True),
        ("0:0:0:0:0:0:0:0", True),
        ("127.0.0.1", False),
        ("::1", False),
        ("10.0.0.5", False),
        ("example.test", False),
        (None, True),
    ],
)
def test_is_unspecified_bind(host, expected):
    assert is_unspecified_bind(host) is expected

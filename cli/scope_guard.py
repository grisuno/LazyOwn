"""Compatibility shim: the scope guard lives in :mod:`core.scope_guard`.

The implementation moved to the core layer so ``core`` and ``modules``
consumers never import upward from ``cli``. This module re-exports the
public surface for existing callers (shell wiring, SDK, skills, tests).
"""

from __future__ import annotations

from core import scope_guard as _impl
from core.scope_guard import *  # noqa: F401,F403


def __getattr__(name: str):
    """Delegate any non-exported attribute to the implementation module."""
    return getattr(_impl, name)

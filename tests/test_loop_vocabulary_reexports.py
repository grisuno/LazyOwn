"""Backward-compatible vocabulary re-exports from modules.lazy_loop."""

from __future__ import annotations

import modules.lazy_loop as loop
from modules.loop import vocabulary


def test_lazy_loop_reexports_every_vocabulary_name():
    """The host module keeps the historical import surface for C2 and plugins."""
    missing = [name for name in vocabulary.__all__ if getattr(loop, name, None) != getattr(vocabulary, name)]
    assert missing == []

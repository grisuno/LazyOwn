"""Filesystem helpers for staged repository working trees."""

from __future__ import annotations

import shutil
from pathlib import Path


def strip_git_traces(tree: Path) -> int:
    """Remove every .git file or directory under the staged tree.

    Args:
        tree: Staged working tree to clean.

    Returns:
        Number of .git traces removed.
    """
    removed = 0
    for candidate in list(tree.rglob(".git")):
        if candidate.is_dir() and not candidate.is_symlink():
            shutil.rmtree(candidate, ignore_errors=True)
        else:
            candidate.unlink(missing_ok=True)
        removed += 1
    return removed


__all__ = ["strip_git_traces"]

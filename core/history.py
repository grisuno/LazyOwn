"""Persistent cmd2 shell history: one path resolver and one reader.

The LazyOwn shell persists its readline history as lzma-compressed JSON
(cmd2's format). That file belongs to the operator, not to the checkout:
every shell boot rewrites it on exit, so a repo-relative path means a
test run (which boots the shell dozens of times) silently replaces the
operator's real history with the test's near-empty one. The default
therefore lives in the per-user data directory, and tests override it
through ``LAZYOWN_HISTORY_FILE`` (an empty value disables persistence).
"""

from __future__ import annotations

import json
import lzma
import os
from pathlib import Path

HISTORY_FILENAME = "LazyOwn_history.dat"
HISTORY_ENV = "LAZYOWN_HISTORY_FILE"

_HISTORY_ITEMS_FIELD = "history_items"
_STATEMENT_FIELD = "statement"
_RAW_FIELD = "raw"


def history_path() -> str | None:
    """Return the persistent history file path; None disables persistence.

    Precedence: the ``LAZYOWN_HISTORY_FILE`` environment variable (an
    empty value disables persistence), then
    ``$XDG_DATA_HOME/lazyown/LazyOwn_history.dat`` (default
    ``~/.local/share/lazyown``).

    Returns:
        The history file path, or None when persistence is disabled.
    """
    override = os.environ.get(HISTORY_ENV)
    if override is not None:
        return override.strip() or None
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return str(Path(base) / "lazyown" / HISTORY_FILENAME)


def read_history(path: str | os.PathLike[str] | None, max_entries: int = 200) -> list[str]:
    """Read operator commands from a cmd2 persistent history file.

    The file is lzma-compressed JSON written by cmd2 on shell exit. A
    missing, empty, unreadable or malformed file degrades to an empty
    list - a broken history must never break a report.

    Args:
        path: History file path (usually :func:`history_path`).
        max_entries: Maximum number of trailing commands to return.

    Returns:
        Ordered command strings, oldest first.
    """
    if path is None or max_entries <= 0:
        return []
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return []
    if not raw:
        return []
    try:
        text = lzma.decompress(raw).decode("utf-8")
    except (lzma.LZMAError, ValueError):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return []
    try:
        document = json.loads(text)
    except ValueError:
        return []
    if not isinstance(document, dict):
        return []
    commands: list[str] = []
    for item in document.get(_HISTORY_ITEMS_FIELD) or []:
        if not isinstance(item, dict):
            continue
        statement = item.get(_STATEMENT_FIELD)
        if isinstance(statement, dict):
            command = str(statement.get(_RAW_FIELD, "") or "")
        else:
            command = str(statement or "")
        command = command.strip()
        if command:
            commands.append(command)
    return commands[-max_entries:]


__all__ = ["HISTORY_ENV", "HISTORY_FILENAME", "history_path", "read_history"]

"""Persisted CLI operator session: the identity of the logged-in operator.

``modules.cli_auth`` owns login/logout and writes the session file; this
module is the single lower-layer home for reading it, so core consumers
(legacy key resolution in :mod:`core.crypto`) never import upward from
``modules`` or ``cli``.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
SESSIONS_DIR = BASE_DIR / "sessions"
CLI_SESSION_PATH = SESSIONS_DIR / "cli_session.json"


def read_cli_session() -> dict | None:
    """Read the CLI session file.

    Returns:
        The session mapping, or None when the file is absent or unreadable.
    """
    if not CLI_SESSION_PATH.exists():
        return None
    try:
        with open(CLI_SESSION_PATH) as handle:
            data = json.load(handle)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def current_operator() -> str | None:
    """Return the current operator username, or None if not logged in.

    Returns:
        Username string or None.
    """
    session = read_cli_session()
    if not session:
        return None
    return session.get("username")


def write_cli_session_raw(data: dict[str, Any]) -> None:
    """Write a mapping to the CLI session file atomically (best effort).

    Args:
        data: Session data to persist.
    """
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        tmp = CLI_SESSION_PATH.with_suffix(".tmp")
        with open(tmp, "w") as handle:
            json.dump(data, handle, indent=2)
        os.replace(tmp, CLI_SESSION_PATH)
    except (OSError, TypeError, ValueError) as exc:
        log.debug("cli session write skipped: %s", exc)


def clear_cli_session() -> None:
    """Remove the CLI session file (best effort)."""
    try:
        if CLI_SESSION_PATH.exists():
            CLI_SESSION_PATH.unlink()
    except OSError as exc:
        log.debug("cli session clear skipped: %s", exc)


__all__ = [
    "BASE_DIR",
    "CLI_SESSION_PATH",
    "SESSIONS_DIR",
    "clear_cli_session",
    "current_operator",
    "read_cli_session",
    "write_cli_session_raw",
]

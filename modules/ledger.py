"""JSONL ledger with size-capped rotation, shared by deception surfaces.

One home for the append-heavy deception ledgers (alert and hits rows):
appends are atomic-ish line writes, the file is rotated in place once
it exceeds the cap (oldest half dropped) and reads are newest-first.
Nothing here raises on I/O failures — a full disk or a read-only
session directory degrades the ledger, never the service.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

MAX_LEDGER_BYTES = 5_000_000


def append_row(path: Path, row: dict[str, Any], max_bytes: int = MAX_LEDGER_BYTES) -> bool:
    """Append one JSON row, rotating the file when it outgrows the cap.

    Rotation rewrites the file keeping the newest half of the rows, so
    a publicly exposed decoy port can never grow the ledger without
    bound.

    Args:
        path: Ledger file path.
        row: JSON-safe mapping.
        max_bytes: Rotation threshold.

    Returns:
        True when the row was written.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, default=str) + "\n"
        needs_rotation = False
        try:
            needs_rotation = path.exists() and path.stat().st_size + len(line) > max(1_024, int(max_bytes))
        except OSError:
            needs_rotation = False
        if needs_rotation:
            _rotate(path)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)
        return True
    except OSError:
        return False


def _rotate(path: Path) -> None:
    """Keep the newest half of the rows, rewriting the file in place."""
    try:
        rows = path.read_text(encoding="utf-8", errors="replace").splitlines()
        keep = rows[len(rows) // 2 :]
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def read_rows(path: Path, limit: int = 50) -> list[dict[str, Any]]:
    """Return the most recent rows, newest first.

    Args:
        path: Ledger file path.
        limit: Maximum rows.

    Returns:
        Row mappings (empty when the ledger is missing or unreadable).
    """
    try:
        rows: list[dict[str, Any]] = []
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return rows[-max(1, int(limit)) :][::-1]
    except OSError:
        return []


def now_row(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a row skeleton with the current timestamp.

    Args:
        extra: Fields merged over the skeleton.

    Returns:
        The timestamped mapping.
    """
    row: dict[str, Any] = {"ts": time.time()}
    if extra:
        row.update(extra)
    return row

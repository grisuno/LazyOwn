"""Persistent beacon command/result history storage.

Owns the on-disk JSONL history for beacon results so the C2, the Flask GUI
and GUI2 all replay the same ordered timeline. Kept module-scoped (no Flask
dependency) so it is unit-testable without booting the C2 application.

Contract:
    - ``BeaconHistoryConfig`` holds the storage root and the history suffix.
    - ``append_record`` appends one record (atomic, safe for concurrent implant polls).
    - ``read_records`` returns the ordered records for a beacon.
    - ``records_path`` resolves the history file for a sanitised beacon id.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from modules.security_sanitizers import sanitize_client_id

_log = logging.getLogger(__name__)

DEFAULT_HISTORY_SUFFIX: str = ".records.jsonl"
RECORD_LOCK_TIMEOUT_S: float = 10.0


@dataclass(frozen=True, slots=True)
class BeaconHistoryConfig:
    """Centralised configuration for beacon history storage.

    Attributes:
        base_dir: Root directory that contains the ``sessions`` folder.
        history_suffix: File suffix appended to a beacon id for its history.
    """

    base_dir: Path = field(default_factory=lambda: Path(__file__).resolve().parent.parent)
    history_suffix: str = DEFAULT_HISTORY_SUFFIX

    def sessions_dir(self) -> Path:
        """Return the resolved sessions directory under the base dir."""
        return self.base_dir / "sessions"

    def records_path(self, client_id: str) -> Path:
        """Resolve the history file path for a sanitised beacon client id.

        The resolved path is verified to stay inside the sessions directory
        so a bypassed or weakened sanitisation can never write outside the
        storage root.

        Args:
            client_id: Raw beacon id; it is sanitised against path traversal.

        Returns:
            A :class:`pathlib.Path` inside the sessions directory.

        Raises:
            ValueError: When the resulting path would escape the sessions dir.
        """
        safe_id = "".join(c for c in str(client_id) if c.isalnum() or c in "-_")
        candidate = self.sessions_dir() / f"{safe_id}{self.history_suffix}"
        sessions_root = self.sessions_dir().resolve()
        if sessions_root not in candidate.resolve().parents:
            raise ValueError("beacon history path escapes the sessions directory")
        return candidate


_DEFAULT_CONFIG = BeaconHistoryConfig()


def append_record(record: dict[str, Any], config: BeaconHistoryConfig = _DEFAULT_CONFIG) -> bool:
    """Append one beacon result record to the persistent JSONL history.

    The append runs under the store's cross-process lock and writes a
    single line in append mode, so concurrent beacon polls never
    interleave partial lines or lose each other's records.

    Args:
        record: The normalised beacon record dict.
        config: Storage configuration (defaults to the standard sessions layout).

    Returns:
        True when the append succeeded, False otherwise.
    """
    client_id = str(record.get("client_id", ""))
    if not client_id:
        return False
    path = config.records_path(client_id)
    try:
        from core.atomic_store import file_lock

        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False)
        with file_lock(path, timeout=RECORD_LOCK_TIMEOUT_S):
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
        return True
    except Exception as exc:
        _log.warning("beacon history append failed: %s", exc)
        return False


def _tail_lines(path: Path, limit: int) -> list[str]:
    """Read at most the last ``limit`` lines without loading the whole file."""
    if limit <= 0:
        return []
    block = 64 * 1024
    chunks: list[bytes] = []
    newlines = 0
    with path.open("rb") as handle:
        handle.seek(0, 2)
        position = handle.tell()
        while position > 0 and newlines <= limit:
            read_size = min(block, position)
            position -= read_size
            handle.seek(position)
            data = handle.read(read_size)
            chunks.append(data)
            newlines += data.count(b"\n")
    text = b"".join(reversed(chunks)).decode("utf-8", errors="replace")
    return text.splitlines()[-limit:]


def read_records(
    client_id: str, config: BeaconHistoryConfig = _DEFAULT_CONFIG, limit: int | None = None
) -> list[dict[str, Any]]:
    """Read the ordered JSONL history for a beacon client id (oldest first).

    Args:
        client_id: The beacon id whose history is requested.
        config: Storage configuration.
        limit: When set, only the newest ``limit`` records are parsed, so
            a hot loop pays for the tail instead of the whole campaign.

    Returns:
        A list of record dicts in chronological order.
    """
    path = config.records_path(client_id)
    if not path.is_file():
        return []
    records: list[dict[str, Any]] = []
    try:
        lines = _tail_lines(path, int(limit)) if limit is not None else path.read_text(encoding="utf-8").splitlines()
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                _log.warning("skipping malformed beacon history line")
                continue
    except Exception as exc:
        _log.warning("beacon history read failed: %s", exc)
    return records


def records_path(client_id: str, config: BeaconHistoryConfig = _DEFAULT_CONFIG) -> Path:
    """Resolve the history file path for a beacon client id.

    Args:
        client_id: The beacon id whose history path is requested.
        config: Storage configuration.

    Returns:
        The resolved history file path.
    """
    return config.records_path(client_id)


__all__ = [
    "BeaconHistoryConfig",
    "append_record",
    "read_records",
    "records_path",
    "sanitize_client_id",
]

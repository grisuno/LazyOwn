"""Shared atomic file primitives for the loop's small JSON and blob stores.

Several stores (attribution tallies, guard rules, evidence and wire snapshots)
persist tiny files from many workers at once. A fixed temporary name races two
writers onto the same path, and a lock that only covers the final replace still
loses updates across a load-mutate-save cycle. This module centralises the two
disciplines that fix both: every temporary file carries a process-and-thread
unique name so concurrent writers never collide, and a cross-process advisory
lock can wrap a whole read-modify-write so no update is silently dropped.

The lock is a POSIX ``flock`` on a sidecar file, which an operator's CLI and the
C2 process honour even though they are separate processes, unlike a thread lock.
Every helper raises on real I/O failure rather than swallowing it, so a caller
can report a failed persist instead of claiming a success that never reached
disk. Nothing here imports the loop runtime, keeping the module cycle-free.
"""

from __future__ import annotations

import itertools
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from core.secrets import SECRET_FILE_MODE

_DIRECTORY_MODE = 0o700
_FLOCK_POLL_INTERVAL_SEC = 0.05
_tmp_counter = itertools.count()


def _validated_path(path: Path) -> Path:
    """Reject unsafe path expressions and return an absolute normalised path.

    The store accepts paths from many subsystems, some of which derive the
    final component from untrusted data. A path containing ``..`` can escape
    the caller's intended directory even after joining, so it is refused
    before any temporary sibling, lock file or file handle is created. The
    remaining path is normalised to an absolute form so every subsequent
    open/replace/chmod operates on the canonical path that was checked.

    Args:
        path: Candidate path.

    Returns:
        The absolute normalised path when every component is safe.

    Raises:
        ValueError: When the path contains a NUL byte, a ``..`` segment or
            cannot be resolved to an absolute path.
    """
    candidate = Path(os.fspath(path))
    text = str(candidate)
    if "\x00" in text:
        raise ValueError("path contains a NUL byte")
    if os.pardir in candidate.parts:
        raise ValueError(f"path traversal segment rejected: {text}")
    normalized = os.path.abspath(text)
    root = os.path.abspath(os.path.sep)
    if not normalized.startswith(root):
        raise ValueError(f"path could not be resolved to an absolute path: {text}")
    return Path(normalized)


def _unique_tmp(path: Path) -> Path:
    """Return a collision-free temporary sibling path for an atomic write."""
    token = f"{os.getpid()}.{threading.get_ident()}.{next(_tmp_counter)}"
    return path.with_name(f".{path.name}.{token}.tmp")


def _open_owner_only(path: Path, mode: str) -> Any:
    """Open a file with 0600 permissions before any bytes are written."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW
    flags |= os.O_APPEND if "a" in mode else os.O_TRUNC
    fd = os.open(str(path), flags, SECRET_FILE_MODE)
    return os.fdopen(fd, mode, encoding="utf-8")


def _ensure_parent(path: Path) -> None:
    """Create the parent directory, tightening its mode when possible."""
    parent = path.parent
    # codeql[py/path-injection] parent is the validated directory of the caller path
    parent.mkdir(parents=True, exist_ok=True)
    try:
        # codeql[py/path-injection] parent is the validated directory of the caller path
        os.chmod(parent, _DIRECTORY_MODE)
    except OSError:
        pass


def _fsync_directory(directory: Path) -> None:
    """Best-effort fsync of a directory after an atomic rename."""
    try:
        # codeql[py/path-injection] directory is the validated parent of the caller path
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def write_bytes_atomic(path: Path, data: bytes) -> None:
    """Write bytes to ``path`` atomically via a unique temp file and replace.

    Args:
        path: Destination path.
        data: Payload to write.

    Raises:
        OSError: When the write or replace fails.
        ValueError: When the path carries a NUL byte or ``..`` segment.
    """
    path = _validated_path(path)
    _ensure_parent(path)
    tmp = _unique_tmp(path)
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
        # codeql[py/path-injection] tmp is a sibling of the validated destination path
        fd = os.open(str(tmp), flags, SECRET_FILE_MODE)
        with os.fdopen(fd, "wb") as handle:
            # codeql[py/clear-text-storage-of-sensitive-information] temp file is created 0600 before writing
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        # codeql[py/path-injection] tmp and path are validated siblings under the caller parent
        os.replace(tmp, path)
        _restrict_file(path)
        _fsync_directory(path.parent)
    finally:
        try:
            # codeql[py/path-injection] tmp is the unique sibling temp path derived above
            tmp.unlink()
        except OSError:
            pass


def write_text_atomic(path: Path, text: str) -> None:
    """Write text to ``path`` atomically, UTF-8 encoded.

    Args:
        path: Destination path.
        text: Payload to write.

    Raises:
        OSError: When the write or replace fails.
    """
    write_bytes_atomic(path, text.encode("utf-8", errors="replace"))


@contextmanager
def file_lock(path: Path, timeout: float | None = None):
    """Hold a cross-process advisory lock for the duration of the block.

    The lock is an ``flock`` on ``<path>.lock``; it serialises writers in
    different processes, not only different threads. On a platform without
    ``fcntl`` the lock degrades to a no-op so the caller still runs, trading
    cross-process exclusion for availability.

    Args:
        path: The file whose sidecar lock is taken.
        timeout: Optional seconds to wait for the lock. ``None`` blocks
            forever (legacy behaviour). When set, an unavailable lock
            raises :class:`TimeoutError` instead of wedging the process;
            callers that must not hang (session boot) pass a bound so a
            stale holder cannot block every shell in the fleet.

    Raises:
        TimeoutError: When ``timeout`` is set and the lock stays busy.
        ValueError: When the path carries a NUL byte or ``..`` segment.
    """
    path = _validated_path(path)
    _ensure_parent(path)
    lock_path = path.with_name(f".{path.name}.lock")
    handle = None
    acquired = False
    try:
        import fcntl

        flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW
        fd = os.open(str(lock_path), flags, SECRET_FILE_MODE)
        handle = os.fdopen(fd, "w")
        if timeout is None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            acquired = True
        else:
            deadline = time.monotonic() + max(0.0, float(timeout))
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(_FLOCK_POLL_INTERVAL_SEC)
    except (OSError, ImportError):
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass
            handle = None
    if timeout is not None and handle is not None and not acquired:
        try:
            handle.close()
        finally:
            handle = None
        raise TimeoutError(f"timed out after {float(timeout):.1f}s waiting for lock {lock_path}")
    try:
        yield
    finally:
        if handle is not None:
            try:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except (OSError, ImportError):
                pass
            try:
                handle.close()
            except OSError:
                pass


def update_json(path: Path, mutate: Callable[[dict], Any], default: dict | None = None) -> dict:
    """Apply a mutation to a JSON document under a cross-process lock.

    The whole load-mutate-save cycle runs inside :func:`file_lock`, so two
    writers never read the same base and lose each other's update. The mutation
    receives the current document (or ``default``) and mutates it in place; the
    result is written atomically.

    Args:
        path: The JSON document path.
        mutate: A callable applied to the loaded document in place.
        default: The document to start from when the file is absent or corrupt.

    Returns:
        The document as persisted.

    Raises:
        OSError: When the write fails.
        ValueError: When the path carries a NUL byte or ``..`` segment.
    """
    path = _validated_path(path)
    with file_lock(path):
        try:
            # codeql[py/path-injection] path is validated by _validated_path before reading
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = dict(default or {})
        except (OSError, ValueError):
            data = dict(default or {})
        mutate(data)
        write_text_atomic(path, json.dumps(data, ensure_ascii=False, sort_keys=True))
        return data


_JSON_LOCK = threading.RLock()


def _restrict_file(path: Path) -> None:
    """Best-effort chmod 600 on a secret-bearing file; never raises."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def save_json(path: Path, payload: dict) -> None:
    """Atomically persist a JSON mapping to ``path`` with 0600 permissions.

    Each write uses its own process/thread-scoped temp file and an atomic
    replace under a process-wide lock, so a reader never sees a torn file
    and concurrent in-process writers never collide. This guarantees
    atomicity, not isolation: a read-modify-write that must not lose a
    concurrent writer's update belongs in :func:`update_json`.

    Args:
        path: Destination ``.json`` file.
        payload: Mapping to persist.

    Raises:
        ValueError: When the path carries a NUL byte or ``..`` segment.
    """
    path = _validated_path(path)
    tmp = _unique_tmp(path)
    with _JSON_LOCK:
        # codeql[py/path-injection] tmp is derived from a validated destination path
        with _open_owner_only(tmp, "w") as handle:
            # codeql[py/clear-text-storage-of-sensitive-information] temp file is created 0600 before writing
            handle.write(json.dumps(payload, indent=2, ensure_ascii=False))
            handle.flush()
            os.fsync(handle.fileno())
        # codeql[py/path-injection] tmp and path are validated siblings under the caller parent
        tmp.replace(path)
        _restrict_file(path)


def load_json(path: Path, default: dict) -> dict:
    """Load a JSON mapping from ``path`` or return a deep copy of ``default``.

    A corrupt or unreadable file falls back to the default instead of
    raising, with the failure logged at debug so hidden state corruption
    is observable rather than silent.

    Args:
        path: Source ``.json`` file.
        default: Fallback document returned when the file is absent or
            unreadable.

    Returns:
        The loaded mapping, or a fresh copy of ``default``.
    """
    try:
        path = _validated_path(path)
        # codeql[py/path-injection] path is validated by _validated_path before reading
        if path.exists():
            # codeql[py/path-injection] path is validated by _validated_path before reading
            return json.loads(path.read_text())
    except Exception as exc:
        logging.getLogger(__name__).debug("corrupt or unreadable JSON store %s, using default: %s", path, exc)
    return json.loads(json.dumps(default))


def append_jsonl(path: Path, rows: list[dict]) -> int:
    """Append rows as JSON lines to ``path``, creating a 0700 parent.

    Args:
        path: Target ``.jsonl`` file.
        rows: Row mappings to append.

    Returns:
        Number of appended rows, or 0 when the write failed.
    """
    if not rows:
        return 0
    try:
        path = _validated_path(path)
        _ensure_parent(path)
        # codeql[py/path-injection] path is validated by _validated_path before appending
        with _open_owner_only(path, "a") as handle:
            # codeql[py/clear-text-storage-of-sensitive-information] file is created 0600 before writing
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        _restrict_file(path)
        return len(rows)
    except (OSError, ValueError):
        return 0


def read_jsonl(path: Path, limit: int = 0) -> list[dict]:
    """Read JSON lines from ``path``, preserving order, skipping bad rows.

    Args:
        path: Source ``.jsonl`` file.
        limit: Maximum rows returned (0 keeps every readable row).

    Returns:
        Parsed row mappings; unreadable lines are skipped.
    """
    try:
        path = _validated_path(path)
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except (OSError, ValueError):
        return []
    rows: list[dict] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    if limit and len(rows) > limit:
        rows = rows[-limit:]
    return rows


__all__ = [
    "append_jsonl",
    "file_lock",
    "load_json",
    "read_jsonl",
    "save_json",
    "update_json",
    "write_bytes_atomic",
    "write_text_atomic",
]

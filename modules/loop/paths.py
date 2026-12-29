"""Loop store paths and persistence primitives (leaf, no framework deps).

Single home for the values the loop family shares: the store directory,
its realpath-containment path resolver, the atomic JSON helpers and the
epoch-clock shim. ``modules.lazy_loop`` re-exports these names so the
historical import surface keeps working; tests that need to redirect
state patch THIS module's attributes (``STORE_DIR`` / ``_store_path``),
which both the loop and the extracted stores then observe.
"""

from __future__ import annotations

import contextlib
import os
import re
import time
from pathlib import Path

from core.atomic_store import load_json as _atomic_load_json
from core.atomic_store import save_json as _atomic_save_json
from core.errors import SecurityViolation
from core.paths import realpath_within_base

STORE_DIR = Path(__file__).resolve().parent.parent.parent / "sessions" / "lazy"


def now_epoch() -> float:
    """Return current epoch seconds."""
    return time.time()


def restrict_file(path: Path) -> None:
    """Best-effort chmod 600 on a secret-bearing file; never raises."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def store_path(name: str) -> Path:
    """Return JSON store path, ensuring the directory exists.

    The store name is resolved against the store directory with a
    realpath containment guard so a task-supplied identifier can never
    point outside ``STORE_DIR``.

    Args:
        name: Store filename.

    Returns:
        The resolved absolute path inside ``STORE_DIR``.

    Raises:
        ValueError: When the resolved path escapes the store directory.
    """
    STORE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(STORE_DIR, 0o700)
    except OSError:
        pass
    try:
        path = Path(realpath_within_base(str(STORE_DIR), str(name)))
    except SecurityViolation as exc:
        raise ValueError(f"store path escapes the store directory: {name!r}") from exc
    if path.exists() and not path.is_dir():
        restrict_file(path)
    return path


def load_json(path: Path, default: dict) -> dict:
    """Load JSON mapping from path or return default copy.

    Delegates to :func:`core.atomic_store.load_json` (fail-soft with a
    debug log so hidden state corruption is observable).

    Args:
        path: Source file.
        default: Fallback mapping.

    Returns:
        The loaded mapping or the fallback copy.
    """
    return _atomic_load_json(path, default)


def save_json(path: Path, payload: dict) -> None:
    """Atomically persist payload to path.

    Delegates to :func:`core.atomic_store.save_json`: each write uses its
    own process/thread-scoped temp file and an atomic replace, so a reader
    never sees a torn file. This guarantees atomicity, not isolation: a
    read-modify-write that must not lose a concurrent writer's update
    belongs inside :func:`core.atomic_store.update_json`.

    Args:
        path: Destination file.
        payload: Mapping to persist.
    """
    _atomic_save_json(path, payload)


@contextlib.contextmanager
def store_dir_override(path: str | Path):
    """Temporarily rebind the loop store directory for one isolated run.

    Both this leaf module and the historical ``modules.lazy_loop`` alias are
    rebound so stores that resolve at call time and callers that imported the
    value observe the same directory. The previous values are restored even
    when the body raises.

    Args:
        path: Directory to use while the context is active.

    Yields:
        The resolved override directory.
    """
    global STORE_DIR
    target = Path(path).expanduser()
    if not target.is_absolute():
        target = Path.cwd() / target
    resolved = target.resolve()
    loop_module = None
    previous_loop = None
    try:
        from modules import lazy_loop as loop_module

        previous_loop = loop_module.STORE_DIR
    except ImportError:
        loop_module = None
    previous = STORE_DIR
    STORE_DIR = resolved
    if loop_module is not None:
        loop_module.STORE_DIR = resolved
    try:
        yield STORE_DIR
    finally:
        STORE_DIR = previous
        if loop_module is not None and previous_loop is not None:
            loop_module.STORE_DIR = previous_loop


def traffic_template(command: str) -> str:
    """Group exchanges by URL-template like the traffic proxy index.

    Args:
        command: Executed command line.

    Returns:
        The command with volatile tokens (IPs, ids, counters) normalized.
    """
    text = (command or "").strip()[:300]
    text = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "{host}", text)
    text = re.sub(r"\b[0-9a-f]{8}-[0-9a-f\-\.]{4,}\b", "{id}", text, flags=re.IGNORECASE)
    text = re.sub(r"(?<=/)\d+(?=[/\s]|$)", "{id}", text)
    text = re.sub(r"[0-9]{4,}", "{n}", text)
    return text[:200]

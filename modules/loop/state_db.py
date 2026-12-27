"""Shared SQLite state substrate for loop modules.

One WAL database (``sessions/db/loop_state.db``) backs the loop
primitives that need transactional cross-process semantics: claim
leases and token usage. The file lives under ``sessions/`` so it is
gitignored like every other campaign artefact.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
DB_DIRNAME = "sessions/db"
DB_FILENAME = "loop_state.db"
_BUSY_TIMEOUT_SEC = 10.0
_local = threading.local()
_schema_applied: set[tuple[str, str]] = set()
_schema_lock = threading.Lock()


ENV_LOOP_DB = "LAZYOWN_LOOP_DB"


def default_db_path() -> Path:
    """Return the loop state database path.

    Returns:
        ``LAZYOWN_LOOP_DB`` when exported (isolated benchmark runs), else
        the shared file under sessions.
    """
    raw = str(os.environ.get(ENV_LOOP_DB, "") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return BASE_DIR / DB_DIRNAME / DB_FILENAME


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    """Open a new WAL SQLite connection with a bounded lock wait.

    Args:
        db_path: Database file; defaults to ``sessions/db/loop_state.db``.

    Returns:
        Configured connection (row factory, WAL, busy timeout).
    """
    target = Path(db_path) if db_path else default_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=_BUSY_TIMEOUT_SEC)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        pass
    return conn


def thread_connection(db_path: str | Path | None = None) -> sqlite3.Connection:
    """Return the per-thread connection for a database path."""
    target = str(Path(db_path) if db_path else default_db_path())
    cache = getattr(_local, "conns", None)
    if cache is None:
        cache = {}
        _local.conns = cache
    conn = cache.get(target)
    if conn is None:
        conn = connect(target)
        cache[target] = conn
    return conn


def ensure_schema(script: str, token: str, db_path: str | Path | None = None) -> sqlite3.Connection:
    """Return the per-thread connection with one schema applied once per path.

    The loop state database is the single SQLite source of truth for
    runtime loop state: triggers, the event catalog and cron jobs share
    it with ``engine_events``. Each owning module applies its own tables
    through this helper, keyed by ``(db_path, token)`` so a per-test
    temporary database never reuses another file's applied marker.

    Args:
        script: Idempotent DDL script (``CREATE TABLE IF NOT EXISTS``).
        token: Stable owner name for the schema marker.
        db_path: Optional database path override.

    Returns:
        The configured per-thread connection.
    """
    target = str(Path(db_path) if db_path else default_db_path())
    conn = thread_connection(db_path)
    key = (target, token)
    with _schema_lock:
        if key not in _schema_applied:
            conn.executescript(script)
            conn.commit()
            _schema_applied.add(key)
    return conn


def reset_schema_cache() -> None:
    """Forget applied-schema markers (tests that replace a database file)."""
    with _schema_lock:
        _schema_applied.clear()
        _local.conns = {}

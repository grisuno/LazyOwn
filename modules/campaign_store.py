"""Durable SQLite spine for the campaign timeline.

One WAL database under ``sessions/db/campaign.db`` stores the normalised
campaign events, the per-source read offsets, the world-diff frames and the
artefact manifest rows. The hot loop never writes here: the loop writes its
own ledgers and the campaign indexer drains them off the hot path.

Design contract:
    - Injected path and clock: tests run against a temporary database.
    - Column allowlists: filters never interpolate caller text into SQL.
    - Idempotent inserts: ``id`` is unique, replay is safe.
    - Read-only readers: the C2 queries with ``mode=ro`` and never blocks
      the indexer writer.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
SESSIONS_DIR = BASE_DIR / "sessions"
DB_DIRNAME = "sessions/db"
DB_FILENAME = "campaign.db"
ENV_CAMPAIGN_DB = "LAZYOWN_CAMPAIGN_DB"

BUSY_TIMEOUT_SEC = 10.0
SCHEMA_VERSION = 2
DEFAULT_QUERY_LIMIT = 500
MAX_QUERY_LIMIT = 5000
DEFAULT_RETENTION_DAYS = 30
SECONDS_PER_DAY = 86400

EVENT_COLUMNS: tuple[str, ...] = (
    "id",
    "ts",
    "task_id",
    "intent_id",
    "worker",
    "host",
    "kind",
    "phase",
    "mitre_id",
    "cve",
    "severity",
    "confidence",
    "success",
    "guard",
    "detection_prob",
    "title",
    "text",
    "command",
    "output_ref",
    "artifacts",
    "metadata",
    "source",
    "line_offset",
    "provenance",
    "trust",
)

FILTER_COLUMNS = frozenset(
    {
        "host",
        "task_id",
        "kind",
        "phase",
        "source",
        "worker",
        "guard",
        "severity",
        "provenance",
        "trust",
        "mitre_id",
        "cve",
    }
)
ORDER_COLUMNS = frozenset({"seq", "ts"})
JSON_COLUMNS = frozenset({"artifacts", "metadata"})
BOOL_COLUMNS = frozenset({"success"})

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS campaign_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    ts REAL NOT NULL,
    task_id TEXT NOT NULL DEFAULT '',
    intent_id TEXT NOT NULL DEFAULT '',
    worker TEXT NOT NULL DEFAULT '',
    host TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT '',
    phase TEXT NOT NULL DEFAULT '',
    mitre_id TEXT NOT NULL DEFAULT '',
    cve TEXT NOT NULL DEFAULT '',
    severity TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0,
    success INTEGER NOT NULL DEFAULT 0,
    guard TEXT NOT NULL DEFAULT '',
    detection_prob REAL NOT NULL DEFAULT 0,
    title TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    command TEXT NOT NULL DEFAULT '',
    output_ref TEXT NOT NULL DEFAULT '',
    artifacts TEXT NOT NULL DEFAULT '[]',
    metadata TEXT NOT NULL DEFAULT '{}',
    source TEXT NOT NULL DEFAULT '',
    line_offset INTEGER NOT NULL DEFAULT 0,
    provenance TEXT NOT NULL DEFAULT 'campaign',
    trust TEXT NOT NULL DEFAULT 'untrusted'
);
CREATE INDEX IF NOT EXISTS idx_campaign_events_ts ON campaign_events(ts);
CREATE INDEX IF NOT EXISTS idx_campaign_events_host ON campaign_events(host);
CREATE INDEX IF NOT EXISTS idx_campaign_events_task ON campaign_events(task_id);
CREATE INDEX IF NOT EXISTS idx_campaign_events_kind ON campaign_events(kind);
CREATE INDEX IF NOT EXISTS idx_campaign_events_source ON campaign_events(source);

CREATE TABLE IF NOT EXISTS file_offsets (
    source TEXT PRIMARY KEY,
    size INTEGER NOT NULL DEFAULT 0,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    last_line INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS world_frames (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    ip TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT '',
    port INTEGER NOT NULL DEFAULT 0,
    before TEXT NOT NULL DEFAULT '',
    after TEXT NOT NULL DEFAULT '',
    detected REAL NOT NULL DEFAULT 0,
    UNIQUE(ip, kind, port, detected)
);

CREATE TABLE IF NOT EXISTS artifacts (
    path TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT '',
    task_id TEXT NOT NULL DEFAULT '',
    host TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL DEFAULT 0,
    size INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    provenance TEXT NOT NULL DEFAULT 'campaign',
    trust TEXT NOT NULL DEFAULT 'untrusted',
    fused INTEGER NOT NULL DEFAULT 0
);
"""


def default_db_path() -> Path:
    """Return the campaign spine path.

    Returns:
        ``LAZYOWN_CAMPAIGN_DB`` when exported (tests and isolated runs),
        else ``sessions/db/campaign.db``.
    """
    raw = str(os.environ.get(ENV_CAMPAIGN_DB, "") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return BASE_DIR / DB_DIRNAME / DB_FILENAME


@dataclass(frozen=True)
class Offset:
    """Read position for one ledger source.

    Attributes:
        source: Sessions-relative source path.
        size: Byte offset already processed.
        mtime_ns: Source modification time when the offset was stored.
        last_line: Zero-based index of the last processed line.
        updated_at: Epoch seconds of the last update.
    """

    source: str
    size: int = 0
    mtime_ns: int = 0
    last_line: int = 0
    updated_at: float = 0.0


def _event_values(row: Mapping[str, Any]) -> tuple[Any, ...]:
    """Return one bound-parameter tuple for the event insert.

    Args:
        row: Mapping carrying at least ``id``, ``ts`` and ``source``.

    Returns:
        Values ordered like :data:`EVENT_COLUMNS`.

    Raises:
        ValueError: When the identity fields are missing.
    """
    if not str(row.get("id", "") or "").strip():
        raise ValueError("campaign event without id")
    if not str(row.get("source", "") or "").strip():
        raise ValueError("campaign event without source")
    values: list[Any] = []
    for column in EVENT_COLUMNS:
        value = row.get(column, "")
        if column == "ts":
            value = float(value or 0.0)
        elif column in BOOL_COLUMNS:
            value = 1 if value else 0
        elif column in {"confidence", "detection_prob"}:
            value = float(value or 0.0)
        elif column == "line_offset":
            value = int(value or 0)
        elif column == "artifacts":
            value = json.dumps(list(value or []), ensure_ascii=False)
        elif column == "metadata":
            value = json.dumps(dict(value or {}), ensure_ascii=False, default=str)
        else:
            value = str(value or "")
        values.append(value)
    return tuple(values)


def _row_to_event(row: sqlite3.Row) -> dict[str, Any]:
    """Convert one SQLite row into a typed event mapping."""
    data = dict(row)
    for column in JSON_COLUMNS:
        fallback: Any = {} if column == "metadata" else []
        raw = data.get(column)
        if not raw:
            data[column] = fallback
            continue
        try:
            data[column] = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            data[column] = fallback
    for column in BOOL_COLUMNS:
        data[column] = bool(data.get(column))
    return data


class CampaignStore:
    """Thread-safe access to the campaign spine.

    Args:
        path: Database file override (tests).
        clock: Epoch clock seam.
    """

    def __init__(self, path: Path | str | None = None, *, clock: Any = time.time) -> None:
        self.path = Path(path) if path is not None else default_db_path()
        self._clock = clock
        self._local = threading.local()
        self._lock = threading.Lock()
        self._connections: list[sqlite3.Connection] = []

    def _conn_key(self, readonly: bool) -> str:
        return f"{self.path}|{'ro' if readonly else 'rw'}"

    def _connect(self, readonly: bool) -> sqlite3.Connection | None:
        """Open (or reuse) this thread's connection.

        Args:
            readonly: Open the existing file with ``mode=ro`` and
                ``query_only``; a missing file yields ``None``.

        Returns:
            The connection, or ``None`` for a read-only miss.
        """
        cache = getattr(self._local, "conns", None)
        if cache is None:
            cache = {}
            self._local.conns = cache
        key = self._conn_key(readonly)
        existing = cache.get(key)
        if existing is not None:
            return existing
        if readonly:
            if not self.path.is_file():
                return None
            uri = f"file:{self.path}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_SEC, check_same_thread=False)
            conn.execute("PRAGMA query_only=ON")
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.path), timeout=BUSY_TIMEOUT_SEC, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=10000")
            self._ensure_schema(conn)
        conn.row_factory = sqlite3.Row
        cache[key] = conn
        with self._lock:
            self._connections.append(conn)
        return conn

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        """Create or migrate the schema once per database file."""
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version == SCHEMA_VERSION:
            return
        conn.executescript(_SCHEMA_SQL)
        columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(campaign_events)")}
        if "metadata" not in columns:
            conn.execute("ALTER TABLE campaign_events ADD COLUMN metadata TEXT NOT NULL DEFAULT '{}'")
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        conn.commit()

    def initialize(self) -> None:
        """Create the database and schema eagerly."""
        self._connect(readonly=False)

    def insert_events(self, rows: Iterable[Mapping[str, Any]]) -> int:
        """Insert events idempotently.

        Args:
            rows: Normalised campaign events.

        Returns:
            Number of rows actually inserted.
        """
        conn = self._connect(readonly=False)
        if conn is None:
            raise RuntimeError("campaign spine write connection unavailable")
        prepared = [_event_values(row) for row in rows]
        if not prepared:
            return 0
        placeholders = ", ".join("?" for _ in EVENT_COLUMNS)
        columns = ", ".join(EVENT_COLUMNS)
        with self._lock:
            before = conn.total_changes
            conn.executemany(
                f"INSERT OR IGNORE INTO campaign_events ({columns}) VALUES ({placeholders})",
                prepared,
            )
            conn.commit()
            return int(conn.total_changes - before)

    def query(
        self,
        *,
        from_ts: float | None = None,
        to_ts: float | None = None,
        after_seq: int = 0,
        filters: Mapping[str, str] | None = None,
        limit: int = DEFAULT_QUERY_LIMIT,
        order: str = "seq",
        newest_first: bool = False,
    ) -> list[dict[str, Any]]:
        """Return events matching the filters.

        Args:
            from_ts: Inclusive lower timestamp bound.
            to_ts: Inclusive upper timestamp bound.
            after_seq: Return rows with ``seq > after_seq``.
            filters: Equality filters over :data:`FILTER_COLUMNS`.
            limit: Row cap, clamped to :data:`MAX_QUERY_LIMIT`.
            order: ``seq`` or ``ts``.
            newest_first: Select the newest ``limit`` rows, then return
                them in ascending order (tail mode for long campaigns).

        Returns:
            Event mappings ordered ascending.

        Raises:
            ValueError: For an unknown filter or order column.
        """
        clauses: list[str] = ["seq > ?"]
        params: list[Any] = [int(after_seq)]
        if from_ts is not None:
            clauses.append("ts >= ?")
            params.append(float(from_ts))
        if to_ts is not None:
            clauses.append("ts <= ?")
            params.append(float(to_ts))
        for column, value in (filters or {}).items():
            if column not in FILTER_COLUMNS:
                raise ValueError(f"unsupported campaign filter: {column}")
            text = str(value or "").strip()
            if not text:
                continue
            clauses.append(f"{column} = ?")
            params.append(text)
        order_column = order if order in ORDER_COLUMNS else "seq"
        if order not in ORDER_COLUMNS:
            raise ValueError(f"unsupported campaign order: {order}")
        capped = max(1, min(MAX_QUERY_LIMIT, int(limit)))
        params.append(capped)
        direction = "DESC" if newest_first else "ASC"
        sql = (
            "SELECT * FROM campaign_events WHERE "  # nosec B608 - column names come from a frozenset allowlist
            + " AND ".join(clauses)
            + f" ORDER BY {order_column} {direction}, seq {direction} LIMIT ?"
        )
        conn = self._connect(readonly=True)
        if conn is None:
            return []
        rows = conn.execute(sql, params).fetchall()
        events = [_row_to_event(row) for row in rows]
        if newest_first:
            events.reverse()
        return events

    def get_offset(self, source: str) -> Offset | None:
        """Return the stored read offset for one source."""
        conn = self._connect(readonly=True)
        if conn is None:
            return None
        row = conn.execute("SELECT * FROM file_offsets WHERE source = ?", (source,)).fetchone()
        if row is None:
            return None
        return Offset(
            source=str(row["source"]),
            size=int(row["size"]),
            mtime_ns=int(row["mtime_ns"]),
            last_line=int(row["last_line"]),
            updated_at=float(row["updated_at"]),
        )

    def set_offset(self, offset: Offset) -> None:
        """Persist one source read offset."""
        conn = self._connect(readonly=False)
        if conn is None:
            raise RuntimeError("campaign spine write connection unavailable")
        with self._lock:
            conn.execute(
                "INSERT INTO file_offsets (source, size, mtime_ns, last_line, updated_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(source) DO UPDATE SET "
                "size=excluded.size, mtime_ns=excluded.mtime_ns, "
                "last_line=excluded.last_line, updated_at=excluded.updated_at",
                (offset.source, offset.size, offset.mtime_ns, offset.last_line, offset.updated_at),
            )
            conn.commit()

    def insert_world_frames(self, frames: Iterable[Mapping[str, Any]]) -> int:
        """Insert world-diff frames idempotently."""
        conn = self._connect(readonly=False)
        if conn is None:
            raise RuntimeError("campaign spine write connection unavailable")
        prepared = [
            (
                float(frame.get("ts") or 0.0),
                str(frame.get("ip") or ""),
                str(frame.get("kind") or ""),
                int(frame.get("port") or 0),
                json.dumps(frame.get("before"), ensure_ascii=False, default=str),
                json.dumps(frame.get("after"), ensure_ascii=False, default=str),
                float(frame.get("detected") or frame.get("ts") or 0.0),
            )
            for frame in frames
        ]
        if not prepared:
            return 0
        with self._lock:
            before = conn.total_changes
            conn.executemany(
                "INSERT OR IGNORE INTO world_frames (ts, ip, kind, port, before, after, detected) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                prepared,
            )
            conn.commit()
            return int(conn.total_changes - before)

    def world_frames(self, *, until_ts: float | None = None, ip: str = "") -> list[dict[str, Any]]:
        """Return world frames up to a timestamp."""
        conn = self._connect(readonly=True)
        if conn is None:
            return []
        clauses: list[str] = []
        params: list[Any] = []
        if until_ts is not None:
            clauses.append("detected <= ?")
            params.append(float(until_ts))
        if ip:
            clauses.append("ip = ?")
            params.append(ip)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"SELECT * FROM world_frames{where} ORDER BY detected ASC, seq ASC",  # nosec B608 - constant clauses; bound values
            params,
        ).fetchall()
        frames: list[dict[str, Any]] = []
        for row in rows:
            frame = dict(row)
            for column in ("before", "after"):
                try:
                    frame[column] = json.loads(frame[column] or "null")
                except json.JSONDecodeError:
                    frame[column] = None
            frames.append(frame)
        return frames

    def upsert_artifact(self, entry: Mapping[str, Any]) -> None:
        """Insert or refresh one manifest row."""
        conn = self._connect(readonly=False)
        if conn is None:
            raise RuntimeError("campaign spine write connection unavailable")
        with self._lock:
            conn.execute(
                "INSERT INTO artifacts (path, kind, task_id, host, ts, size, sha256, provenance, trust, fused) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(path) DO UPDATE SET "
                "kind=excluded.kind, task_id=excluded.task_id, host=excluded.host, ts=excluded.ts, "
                "size=excluded.size, sha256=excluded.sha256, provenance=excluded.provenance, "
                "trust=excluded.trust, fused=excluded.fused",
                (
                    str(entry.get("path") or ""),
                    str(entry.get("kind") or ""),
                    str(entry.get("task_id") or ""),
                    str(entry.get("host") or ""),
                    float(entry.get("ts") or 0.0),
                    int(entry.get("size") or 0),
                    str(entry.get("sha256") or ""),
                    str(entry.get("provenance") or "campaign"),
                    str(entry.get("trust") or "untrusted"),
                    1 if entry.get("fused") else 0,
                ),
            )
            conn.commit()

    def artifacts(self) -> list[dict[str, Any]]:
        """Return every manifest row."""
        conn = self._connect(readonly=True)
        if conn is None:
            return []
        rows = conn.execute("SELECT * FROM artifacts ORDER BY path ASC").fetchall()
        entries: list[dict[str, Any]] = []
        for row in rows:
            entry = dict(row)
            entry["fused"] = bool(entry.get("fused"))
            entries.append(entry)
        return entries

    def artifact(self, path: str) -> dict[str, Any] | None:
        """Return one manifest row by sessions-relative path."""
        conn = self._connect(readonly=True)
        if conn is None:
            return None
        row = conn.execute("SELECT * FROM artifacts WHERE path = ?", (path,)).fetchone()
        if row is None:
            return None
        entry = dict(row)
        entry["fused"] = bool(entry.get("fused"))
        return entry

    def stats(self) -> dict[str, Any]:
        """Return spine counters."""
        conn = self._connect(readonly=True)
        if conn is None:
            return {"events": 0, "sources": 0, "artifacts": 0, "world_frames": 0, "min_ts": 0.0, "max_ts": 0.0}
        events = int(conn.execute("SELECT COUNT(*) FROM campaign_events").fetchone()[0])
        sources = int(conn.execute("SELECT COUNT(*) FROM file_offsets").fetchone()[0])
        artifacts = int(conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0])
        frames = int(conn.execute("SELECT COUNT(*) FROM world_frames").fetchone()[0])
        span = conn.execute("SELECT MIN(ts), MAX(ts) FROM campaign_events").fetchone()
        return {
            "events": events,
            "sources": sources,
            "artifacts": artifacts,
            "world_frames": frames,
            "min_ts": float(span[0] or 0.0),
            "max_ts": float(span[1] or 0.0),
        }

    def max_seq(self) -> int:
        """Return the highest stored sequence number."""
        conn = self._connect(readonly=True)
        if conn is None:
            return 0
        row = conn.execute("SELECT MAX(seq) FROM campaign_events").fetchone()
        return int(row[0] or 0)

    def prune(self, before_ts: float) -> dict[str, int]:
        """Delete events and frames older than a timestamp.

        Args:
            before_ts: Epoch cutoff; rows strictly older are removed.

        Returns:
            Deleted row counts per table.
        """
        conn = self._connect(readonly=False)
        if conn is None:
            raise RuntimeError("campaign spine write connection unavailable")
        with self._lock:
            events = conn.execute("DELETE FROM campaign_events WHERE ts < ?", (float(before_ts),)).rowcount
            frames = conn.execute("DELETE FROM world_frames WHERE detected < ?", (float(before_ts),)).rowcount
            conn.commit()
        return {"events": int(events), "world_frames": int(frames)}

    def prune_days(self, days: int = DEFAULT_RETENTION_DAYS) -> dict[str, int]:
        """Apply day-based retention using the injected clock."""
        cutoff = float(self._clock()) - max(1, int(days)) * SECONDS_PER_DAY
        return self.prune(cutoff)

    def close(self) -> None:
        """Close every connection opened by this store."""
        with self._lock:
            for conn in self._connections:
                try:
                    conn.close()
                except sqlite3.Error:
                    continue
            self._connections.clear()
        self._local = threading.local()

    def __enter__(self) -> CampaignStore:
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()


__all__ = [
    "CampaignStore",
    "DEFAULT_QUERY_LIMIT",
    "DEFAULT_RETENTION_DAYS",
    "EVENT_COLUMNS",
    "FILTER_COLUMNS",
    "Offset",
    "SCHEMA_VERSION",
    "default_db_path",
]

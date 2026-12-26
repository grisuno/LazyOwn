"""Flag-gated swarm substrate: SQLite claims, leases and eligibility.

All swarm coordination state lives in the shared loop database
(``sessions/db/loop_state.db``) as WAL rows. Claims are transactional:
one worker wins a ``(task_id, family, target)`` slot or one intent, a
heartbeat extends the lease, and an expired lease is reaped back into
the claimable pool without any JSON sidecar or file lock.

The module is fail-soft and opt-in: callers decide whether the swarm
flag is enabled before using these primitives, so the default single
planner/worker loop keeps its existing behaviour.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Iterable, Mapping
from typing import Any

from modules.loop import state_db

SCHEMA_TOKEN = "swarm_claims"
DEFAULT_LEASE_SEC = 60.0
MAX_FAMILY_CHARS = 160
MAX_TARGET_CHARS = 255
MAX_WORKER_CHARS = 80
MAX_ROLE_CHARS = 40
MAX_INTENT_CHARS = 120

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS swarm_claims (
    intent_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    worker TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT '',
    family TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT '',
    lease_until REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_swarm_claims_family
    ON swarm_claims(task_id, family, target) WHERE family != '';
CREATE INDEX IF NOT EXISTS idx_swarm_claims_lease ON swarm_claims(lease_until);
CREATE INDEX IF NOT EXISTS idx_swarm_claims_task ON swarm_claims(task_id, lease_until);
"""

_WRITE_LOCK = threading.RLock()


def _clean(value: Any, limit: int) -> str:
    """Return one bounded single-line string."""
    text = " ".join(str(value if value is not None else "").split())
    return text[: max(1, int(limit))]


def family_for(command: str = "", target: str = "", family: str = "") -> str:
    """Resolve the dedupe family for one intent command.

    Args:
        command: Command line the intent would execute.
        target: Target host fallback.
        family: Explicit family label (wins when non-empty).

    Returns:
        Family key derived from :func:`modules.lazy_ledger.key_from_command`
        when a command is present, else the explicit family.
    """
    explicit = _clean(family, MAX_FAMILY_CHARS)
    if explicit:
        return explicit
    text = str(command or "").strip()
    if not text:
        return ""
    try:
        from modules.lazy_ledger import key_from_command

        return _clean(key_from_command(text, str(target or "")), MAX_FAMILY_CHARS)
    except Exception:
        return _clean(text.split()[0] if text.split() else "", MAX_FAMILY_CHARS)


class SwarmClaimStore:
    """Transactional SQLite claims/leases for swarm workers."""

    def __init__(self, task_id: str = "", *, db_path: str | Any | None = None, clock: Any = time.time) -> None:
        """Bind the claim scope and optional database/clock overrides.

        Args:
            task_id: Task scope; empty covers the global scope.
            db_path: Optional loop database path override (tests).
            clock: Injectable epoch clock.
        """
        self.task_id = _clean(task_id, MAX_INTENT_CHARS)
        self._db_path = db_path
        self._clock = clock

    def _conn(self) -> sqlite3.Connection:
        """Return the shared loop DB connection with the claim schema."""
        return state_db.ensure_schema(SCHEMA_SQL, SCHEMA_TOKEN, self._db_path)

    @staticmethod
    def _begin(conn: sqlite3.Connection) -> None:
        """Start an immediate write transaction."""
        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        """Decode one claim row into a plain mapping."""
        return {
            "intent_id": str(row["intent_id"]),
            "task_id": str(row["task_id"]),
            "worker": str(row["worker"]),
            "role": str(row["role"]),
            "family": str(row["family"]),
            "target": str(row["target"]),
            "lease_until": float(row["lease_until"]),
            "updated_at": float(row["updated_at"]),
        }

    def _purge_expired(self, conn: sqlite3.Connection, task_id: str, now: float) -> None:
        """Delete every expired claim inside one task scope."""
        conn.execute("DELETE FROM swarm_claims WHERE task_id = ? AND lease_until <= ?", (task_id, float(now)))

    def claim(
        self,
        intent_id: str,
        *,
        worker: str,
        role: str = "",
        family: str = "",
        target: str = "",
        ttl_sec: float = DEFAULT_LEASE_SEC,
        task_id: str | None = None,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Atomically claim one intent and its family/target slot.

        Args:
            intent_id: Intent identifier (primary key).
            worker: Worker identity taking the claim.
            role: Optional swarm role label.
            family: Dedupe family (see :func:`family_for`).
            target: Target host.
            ttl_sec: Lease duration in seconds.
            task_id: Optional task scope override.
            now: Clock override (tests).

        Returns:
            The claim row when acquired/renewed, or ``None`` when another
            live claim owns the intent or family/target slot.
        """
        key = _clean(intent_id, MAX_INTENT_CHARS)
        who = _clean(worker, MAX_WORKER_CHARS) or "worker"
        scope = _clean(task_id if task_id is not None else self.task_id, MAX_INTENT_CHARS)
        fam = _clean(family, MAX_FAMILY_CHARS)
        tgt = _clean(target, MAX_TARGET_CHARS)
        stamp = float(now if now is not None else self._clock())
        lease_until = stamp + max(1.0, float(ttl_sec or DEFAULT_LEASE_SEC))
        if not key:
            return None
        conn = self._conn()
        with _WRITE_LOCK:
            self._begin(conn)
            try:
                self._purge_expired(conn, scope, stamp)
                existing = conn.execute("SELECT * FROM swarm_claims WHERE intent_id = ?", (key,)).fetchone()
                if existing is not None:
                    current = self._row(existing)
                    if current["task_id"] != scope or current["worker"] != who:
                        conn.commit()
                        return None
                    conn.execute(
                        "UPDATE swarm_claims SET role = ?, family = ?, target = ?, lease_until = ?, updated_at = ?"
                        " WHERE intent_id = ?",
                        (_clean(role, MAX_ROLE_CHARS), fam, tgt, lease_until, stamp, key),
                    )
                    conn.commit()
                    return {
                        **current,
                        "role": _clean(role, MAX_ROLE_CHARS),
                        "family": fam,
                        "target": tgt,
                        "lease_until": lease_until,
                        "updated_at": stamp,
                    }
                if fam:
                    conflict = conn.execute(
                        "SELECT intent_id FROM swarm_claims WHERE task_id = ? AND family = ? AND target = ?",
                        (scope, fam, tgt),
                    ).fetchone()
                    if conflict is not None:
                        conn.commit()
                        return None
                conn.execute(
                    "INSERT INTO swarm_claims (intent_id, task_id, worker, role, family, target, lease_until, updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?)",
                    (key, scope, who, _clean(role, MAX_ROLE_CHARS), fam, tgt, lease_until, stamp),
                )
                conn.commit()
                return {
                    "intent_id": key,
                    "task_id": scope,
                    "worker": who,
                    "role": _clean(role, MAX_ROLE_CHARS),
                    "family": fam,
                    "target": tgt,
                    "lease_until": lease_until,
                    "updated_at": stamp,
                }
            except sqlite3.IntegrityError:
                conn.rollback()
                return None
            except Exception:
                conn.rollback()
                raise

    def claim_next(
        self,
        candidates: Iterable[Mapping[str, Any]],
        *,
        worker: str,
        role: str = "",
        ttl_sec: float = DEFAULT_LEASE_SEC,
        task_id: str | None = None,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Claim the first eligible intent candidate for one worker.

        Candidate mappings carry ``intent_id`` (or ``id``), optional
        ``command``/``family`` and ``target``. The family is always derived
        through :func:`modules.lazy_ledger.key_from_command` when a command
        is present and no explicit family was supplied.
        """
        for candidate in candidates or ():
            if not isinstance(candidate, Mapping):
                continue
            intent_id = str(candidate.get("intent_id", candidate.get("id", "")) or "")
            target = str(candidate.get("target", "") or "")
            family = family_for(str(candidate.get("command", "") or ""), target, str(candidate.get("family", "") or ""))
            claimed = self.claim(
                intent_id,
                worker=worker,
                role=str(candidate.get("role", role) or role),
                family=family,
                target=target,
                ttl_sec=ttl_sec,
                task_id=task_id,
                now=now,
            )
            if claimed is not None:
                return claimed
        return None

    def heartbeat(
        self,
        intent_id: str,
        *,
        worker: str = "",
        ttl_sec: float = DEFAULT_LEASE_SEC,
        task_id: str | None = None,
        now: float | None = None,
    ) -> bool:
        """Extend a live claim's lease when the worker still owns it."""
        key = _clean(intent_id, MAX_INTENT_CHARS)
        who = _clean(worker, MAX_WORKER_CHARS)
        scope = _clean(task_id if task_id is not None else self.task_id, MAX_INTENT_CHARS)
        stamp = float(now if now is not None else self._clock())
        lease_until = stamp + max(1.0, float(ttl_sec or DEFAULT_LEASE_SEC))
        conn = self._conn()
        with _WRITE_LOCK:
            self._begin(conn)
            try:
                row = conn.execute(
                    "SELECT * FROM swarm_claims WHERE intent_id = ? AND task_id = ? AND lease_until > ?",
                    (key, scope, stamp),
                ).fetchone()
                if row is None:
                    conn.commit()
                    return False
                if who and str(row["worker"]) != who:
                    conn.commit()
                    return False
                conn.execute(
                    "UPDATE swarm_claims SET lease_until = ?, updated_at = ? WHERE intent_id = ?",
                    (lease_until, stamp, key),
                )
                conn.commit()
                return True
            except Exception:
                conn.rollback()
                raise

    def release(
        self,
        intent_id: str,
        *,
        worker: str = "",
        task_id: str | None = None,
    ) -> bool:
        """Drop one claim when owned by the worker (or unconditionally)."""
        key = _clean(intent_id, MAX_INTENT_CHARS)
        who = _clean(worker, MAX_WORKER_CHARS)
        scope = _clean(task_id if task_id is not None else self.task_id, MAX_INTENT_CHARS)
        conn = self._conn()
        with _WRITE_LOCK:
            self._begin(conn)
            try:
                if who:
                    cursor = conn.execute(
                        "DELETE FROM swarm_claims WHERE intent_id = ? AND task_id = ? AND worker = ?",
                        (key, scope, who),
                    )
                else:
                    cursor = conn.execute(
                        "DELETE FROM swarm_claims WHERE intent_id = ? AND task_id = ?",
                        (key, scope),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return int(cursor.rowcount or 0) > 0

    def reap(self, *, now: float | None = None, task_id: str | None = None) -> list[dict[str, Any]]:
        """Delete and return every expired claim (requeueable intents)."""
        stamp = float(now if now is not None else self._clock())
        scope = _clean(task_id if task_id is not None else self.task_id, MAX_INTENT_CHARS)
        conn = self._conn()
        with _WRITE_LOCK:
            self._begin(conn)
            try:
                rows = conn.execute(
                    "SELECT * FROM swarm_claims WHERE task_id = ? AND lease_until <= ? ORDER BY intent_id",
                    (scope, stamp),
                ).fetchall()
                expired = [self._row(row) for row in rows]
                if expired:
                    conn.execute("DELETE FROM swarm_claims WHERE task_id = ? AND lease_until <= ?", (scope, stamp))
                conn.commit()
                return expired
            except Exception:
                conn.rollback()
                raise

    def active(self, *, now: float | None = None, task_id: str | None = None) -> list[dict[str, Any]]:
        """Return live claims for one task scope ordered by intent id."""
        stamp = float(now if now is not None else self._clock())
        scope = _clean(task_id if task_id is not None else self.task_id, MAX_INTENT_CHARS)
        rows = self._conn().execute(
            "SELECT * FROM swarm_claims WHERE task_id = ? AND lease_until > ? ORDER BY intent_id",
            (scope, stamp),
        ).fetchall()
        return [self._row(row) for row in rows]

    def summary(self, *, now: float | None = None, task_id: str | None = None) -> dict[str, Any]:
        """Return active/expired claim counters for dashboards."""
        stamp = float(now if now is not None else self._clock())
        scope = _clean(task_id if task_id is not None else self.task_id, MAX_INTENT_CHARS)
        rows = self._conn().execute("SELECT * FROM swarm_claims WHERE task_id = ?", (scope,)).fetchall()
        active = sum(1 for row in rows if float(row["lease_until"]) > stamp)
        return {"task_id": scope, "claims": len(rows), "active": active, "expired": len(rows) - active}


def enabled(payload: Mapping[str, Any] | None = None) -> bool:
    """Return whether swarm mode is enabled (default false)."""
    if payload is None:
        try:
            from core.config import load_payload

            payload = load_payload() or {}
        except Exception:
            payload = {}
    section = (payload or {}).get("orchestrator", {}).get("swarm") if isinstance(payload, Mapping) else {}
    value = section.get("enabled", False) if isinstance(section, Mapping) else (payload or {}).get("loop_swarm_enabled", False)
    return bool(value)


__all__ = [
    "DEFAULT_LEASE_SEC",
    "SCHEMA_SQL",
    "SwarmClaimStore",
    "enabled",
    "family_for",
]

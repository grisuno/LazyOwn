"""Claim leases with heartbeat for the lazy loop frontier.

Implements the LazyOwn lease model (HeartbeatIntentClaim / SettleIntentClaim)
onto SQLite: a claim is a transactional row under ``BEGIN IMMEDIATE``,
extended by heartbeats, and provably dead claims are swept back to
pending. The in-memory JSON graph keeps being the display truth; the
lease store owns the cross-process "who owns this intent now" question
and survives crashes, which the flock-CAS alone never did.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from modules.loop.state_db import thread_connection

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS loop_leases (
    task_id TEXT NOT NULL,
    node_id INTEGER NOT NULL,
    worker TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    expires_at REAL NOT NULL,
    settled INTEGER NOT NULL DEFAULT 0,
    settled_at REAL NOT NULL DEFAULT 0,
    token INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (task_id, node_id)
);
CREATE TABLE IF NOT EXISTS loop_lease_tokens (
    task_id TEXT NOT NULL,
    node_id INTEGER NOT NULL,
    token INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (task_id, node_id)
);
"""


class LeaseStoreError(RuntimeError):
    """Raised when the lease store cannot complete an operation."""

DEFAULT_LEASE_TTL_SEC = 900.0
DEFAULT_LEASE_WAIT_SEC = 120.0
MAX_LEASE_WAIT_SEC = 300.0
LEASE_POLL_INTERVAL_SEC = 0.25
SETTLED_RETENTION_SEC = 7 * 24 * 3600.0


@dataclass
class Lease:
    """One live claim over a task intent."""

    task_id: str
    node_id: int
    worker: str
    expires_at: float
    token: int = 0


class LeaseStore:
    """Transactional claim leases keyed by (task_id, node_id).

    Args:
        db_path: Optional SQLite path override (tests); defaults to
            ``sessions/db/loop_state.db``.
    """

    def __init__(self, db_path: str | None = None, *, clock: Callable[[], float] | None = None) -> None:
        self._db_path = db_path
        self._clock = clock
        self._local = threading.local()
        conn = self._conn()
        conn.executescript(SCHEMA_SQL)
        columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(loop_leases)").fetchall()}
        if "token" not in columns:
            conn.execute("ALTER TABLE loop_leases ADD COLUMN token INTEGER NOT NULL DEFAULT 0")
        self._seed_tokens(conn)
        conn.commit()

    def _seed_tokens(self, conn) -> None:
        """Seed the monotonic token table from legacy lease rows."""
        for row in conn.execute("SELECT task_id, node_id, token FROM loop_leases WHERE token > 0").fetchall():
            current = conn.execute(
                "SELECT token FROM loop_lease_tokens WHERE task_id = ? AND node_id = ?",
                (row["task_id"], int(row["node_id"])),
            ).fetchone()
            value = int(row["token"] or 0)
            if current is None:
                conn.execute(
                    "INSERT INTO loop_lease_tokens (task_id, node_id, token) VALUES (?, ?, ?)",
                    (row["task_id"], int(row["node_id"]), value),
                )
            elif value > int(current["token"] or 0):
                conn.execute(
                    "UPDATE loop_lease_tokens SET token = ? WHERE task_id = ? AND node_id = ?",
                    (value, row["task_id"], int(row["node_id"])),
                )

    def _next_token(self, conn, task_id: str, node_id: int, observed: int = 0) -> int:
        """Allocate the next monotonic fencing token for one lease key."""
        row = conn.execute(
            "SELECT token FROM loop_lease_tokens WHERE task_id = ? AND node_id = ?",
            (task_id, int(node_id)),
        ).fetchone()
        current = max(observed, int(row["token"] or 0) if row is not None else 0)
        token = current + 1
        if row is None:
            conn.execute(
                "INSERT INTO loop_lease_tokens (task_id, node_id, token) VALUES (?, ?, ?)",
                (task_id, int(node_id), token),
            )
        else:
            conn.execute(
                "UPDATE loop_lease_tokens SET token = ? WHERE task_id = ? AND node_id = ?",
                (token, task_id, int(node_id)),
            )
        return token

    def _conn(self):
        """Return the per-thread connection."""
        return thread_connection(self._db_path)

    def _now(self) -> float:
        """Return the reference clock."""
        return self._clock() if self._clock is not None else time.time()

    def try_claim(
        self, task_id: str, node_id: int, worker: str = "", ttl_sec: float = DEFAULT_LEASE_TTL_SEC
    ) -> Lease | None:
        """Acquire or refresh the lease for one intent, or fail when held.

        The CAS runs inside ``BEGIN IMMEDIATE``: only one concurrent
        claimer (or process) wins the row; a settled intent never
        re-claims.

        Returns:
            The new :class:`Lease` when the claim is taken, else None.
        """
        now = self._now()
        conn = self._conn()
        token = 1
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT settled, expires_at, token FROM loop_leases WHERE task_id = ? AND node_id = ?",
                (task_id, int(node_id)),
            ).fetchone()
            if row is None:
                token = self._next_token(conn, task_id, node_id, 0)
                conn.execute(
                    "INSERT INTO loop_leases (task_id, node_id, worker, created, expires_at, token) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (task_id, int(node_id), str(worker or ""), now, now + float(ttl_sec), token),
                )
            elif int(row["settled"]):
                conn.execute("ROLLBACK")
                return None
            elif float(row["expires_at"]) > now:
                conn.execute("ROLLBACK")
                return None
            else:
                token = self._next_token(conn, task_id, node_id, int(row["token"] or 0))
                conn.execute(
                    "UPDATE loop_leases SET worker = ?, created = ?, expires_at = ?, settled = 0, settled_at = 0, "
                    "token = ? WHERE task_id = ? AND node_id = ?",
                    (str(worker or ""), now, now + float(ttl_sec), token, task_id, int(node_id)),
                )
            conn.commit()
        except Exception as exc:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise LeaseStoreError(f"lease claim failed: {exc}") from exc
        return Lease(
            task_id=task_id,
            node_id=int(node_id),
            worker=str(worker or ""),
            expires_at=now + float(ttl_sec),
            token=token,
        )

    def heartbeat(
        self,
        task_id: str,
        node_id: int,
        ttl_sec: float = DEFAULT_LEASE_TTL_SEC,
        *,
        token: int | None = None,
    ) -> bool:
        """Extend one live lease; stale tokens, settled or expired leases fail."""
        conn = self._conn()
        now = self._now()
        query = (
            "UPDATE loop_leases SET expires_at = ? WHERE task_id = ? AND node_id = ? AND settled = 0 AND expires_at > ?"
        )
        params: list[object] = [now + float(ttl_sec), task_id, int(node_id), now]
        if token is not None:
            query += " AND token = ?"
            params.append(int(token))
        try:
            cur = conn.execute(query, params)
            conn.commit()
        except Exception as exc:
            raise LeaseStoreError(f"lease heartbeat failed: {exc}") from exc
        return cur.rowcount > 0

    def settle(self, task_id: str, node_id: int, *, token: int | None = None) -> bool:
        """Mark the lease settled so the intent can never be claimed again."""
        conn = self._conn()
        now = self._now()
        query = "UPDATE loop_leases SET settled = 1, settled_at = ? WHERE task_id = ? AND node_id = ? AND settled = 0"
        params: list[object] = [now, task_id, int(node_id)]
        if token is not None:
            query += " AND token = ?"
            params.append(int(token))
        try:
            cur = conn.execute(query, params)
            conn.commit()
        except Exception as exc:
            raise LeaseStoreError(f"lease settle failed: {exc}") from exc
        return cur.rowcount > 0

    def release(self, task_id: str, node_id: int, *, token: int | None = None) -> bool:
        """Drop the lease row so the intent becomes claimable again."""
        conn = self._conn()
        query = "DELETE FROM loop_leases WHERE task_id = ? AND node_id = ?"
        params: list[object] = [task_id, int(node_id)]
        if token is not None:
            query += " AND token = ?"
            params.append(int(token))
        try:
            cur = conn.execute(query, params)
            conn.commit()
        except Exception as exc:
            raise LeaseStoreError(f"lease release failed: {exc}") from exc
        return cur.rowcount > 0

    def list_active(self, task_id: str) -> list[dict]:
        """Return every unexpired, unsettled lease of one task.

        Args:
            task_id: Task whose live claims are listed.

        Returns:
            Rows with ``node_id``, ``worker``, ``created``, ``expires_at`` and
            ``age_seconds``, ordered by node id. Store errors return an empty
            list so a display caller never blocks the loop.
        """
        try:
            rows = (
                self._conn()
                .execute(
                    "SELECT node_id, worker, created, expires_at FROM loop_leases "
                    "WHERE task_id = ? AND settled = 0 AND expires_at > ? ORDER BY node_id",
                    (str(task_id), self._now()),
                )
                .fetchall()
            )
        except Exception:
            return []
        now = self._now()
        return [
            {
                "node_id": int(row["node_id"]),
                "worker": str(row["worker"]),
                "created": float(row["created"]),
                "expires_at": float(row["expires_at"]),
                "age_seconds": max(0, int(now - float(row["created"]))),
            }
            for row in rows
        ]

    def active(self, task_id: str, node_id: int) -> bool:
        """Return True when an unexpired, unsettled lease exists."""
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT settled, expires_at FROM loop_leases WHERE task_id = ? AND node_id = ?",
                (task_id, int(node_id)),
            ).fetchone()
        except Exception:
            return False
        if row is None:
            return False
        return not int(row["settled"]) and float(row["expires_at"]) > self._now()

    def wait_free(
        self,
        task_id: str,
        node_id: int,
        worker: str = "",
        max_wait_s: float = DEFAULT_LEASE_WAIT_SEC,
        ttl_sec: float = DEFAULT_LEASE_TTL_SEC,
    ) -> dict:
        """Wait server-side for one intent's lease, then claim it.

        Polls the lease row instead of sleeping in a shell: a held lease is
        waited on until it is released, settles or goes stale, bounded by
        ``max_wait_s`` (capped at :data:`MAX_LEASE_WAIT_SEC`).

        Args:
            task_id: Task owning the intent.
            node_id: Intent node whose lease is awaited.
            worker: Worker name recorded on the claim.
            max_wait_s: Requested wait bound in seconds.
            ttl_sec: TTL of the claim taken once the lease is free.

        Returns:
            Mapping with ``node_id``, ``waited_seconds``,
            ``max_wait_seconds``, ``free`` and ``claimed``.
        """
        limit = min(max(float(max_wait_s), 0.0), MAX_LEASE_WAIT_SEC)
        started = self._now()
        deadline = started + limit
        while True:
            if not self.active(task_id, node_id):
                lease = self.try_claim(task_id, node_id, worker, ttl_sec=ttl_sec)
                return {
                    "node_id": int(node_id),
                    "waited_seconds": int(max(0.0, self._now() - started)),
                    "max_wait_seconds": int(limit),
                    "free": True,
                    "claimed": lease is not None,
                }
            remaining = deadline - self._now()
            if remaining <= 0:
                return {
                    "node_id": int(node_id),
                    "waited_seconds": int(max(0.0, self._now() - started)),
                    "max_wait_seconds": int(limit),
                    "free": False,
                    "claimed": False,
                }
            time.sleep(min(LEASE_POLL_INTERVAL_SEC, remaining))

    def sweep(self, now: float | None = None) -> list[tuple[str, int]]:
        """Drop expired live leases and return the freed claims.

        Returns:
            List of ``(task_id, node_id)`` whose leases expired; the
            caller resets those graph nodes back to pending.
        """
        conn = self._conn()
        reference = float(now if now is not None else self._now())
        freed: list[tuple[str, int]] = []
        try:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT task_id, node_id FROM loop_leases WHERE settled = 0 AND expires_at < ?",
                (reference,),
            ).fetchall()
            for row in rows:
                freed.append((str(row["task_id"]), int(row["node_id"])))
            if freed:
                conn.execute(
                    "DELETE FROM loop_leases WHERE settled = 0 AND expires_at < ?",
                    (reference,),
                )
            conn.execute(
                "DELETE FROM loop_leases WHERE settled = 1 AND settled_at > 0 AND settled_at < ?",
                (reference - SETTLED_RETENTION_SEC,),
            )
            conn.commit()
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            return []
        return freed

    def counts(self) -> dict[str, int]:
        """Return live, expired and settled lease counts (observability)."""
        conn = self._conn()
        now = self._now()
        try:
            row = conn.execute(
                "SELECT "
                "SUM(CASE WHEN settled = 0 AND expires_at > ? THEN 1 ELSE 0 END) AS live, "
                "SUM(CASE WHEN settled = 0 AND expires_at <= ? THEN 1 ELSE 0 END) AS expired, "
                "SUM(CASE WHEN settled = 1 THEN 1 ELSE 0 END) AS settled "
                "FROM loop_leases",
                (now, now),
            ).fetchone()
        except Exception:
            return {"live": 0, "expired": 0, "settled": 0, "degraded": 1}
        return {
            "live": int(row["live"] or 0),
            "expired": int(row["expired"] or 0),
            "settled": int(row["settled"] or 0),
            "degraded": 0,
        }

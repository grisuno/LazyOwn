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

import os
import sqlite3
import threading
import time
from collections.abc import Iterable, Mapping, Sequence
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
_TX_LOCAL = threading.local()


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
        """Start an immediate transaction or a savepoint on a shared connection."""
        nested = bool(conn.in_transaction)
        _TX_LOCAL.nested = nested
        if nested:
            conn.execute("SAVEPOINT swarm_claim")
        else:
            conn.execute("BEGIN IMMEDIATE")

    @staticmethod
    def _finish(conn: sqlite3.Connection, *, commit: bool) -> None:
        """Commit or roll back only the transaction/savepoint this store owns."""
        nested = bool(getattr(_TX_LOCAL, "nested", False))
        if nested:
            if commit:
                conn.execute("RELEASE SAVEPOINT swarm_claim")
            else:
                conn.execute("ROLLBACK TO SAVEPOINT swarm_claim")
                conn.execute("RELEASE SAVEPOINT swarm_claim")
            return
        if commit:
            conn.commit()
        else:
            conn.rollback()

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
                        self._finish(conn, commit=True)
                        return None
                    conn.execute(
                        "UPDATE swarm_claims SET role = ?, family = ?, target = ?, lease_until = ?, updated_at = ?"
                        " WHERE intent_id = ?",
                        (_clean(role, MAX_ROLE_CHARS), fam, tgt, lease_until, stamp, key),
                    )
                    self._finish(conn, commit=True)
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
                        self._finish(conn, commit=True)
                        return None
                conn.execute(
                    "INSERT INTO swarm_claims (intent_id, task_id, worker, role, family, target, lease_until, updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?)",
                    (key, scope, who, _clean(role, MAX_ROLE_CHARS), fam, tgt, lease_until, stamp),
                )
                self._finish(conn, commit=True)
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
                self._finish(conn, commit=False)
                return None
            except Exception:
                self._finish(conn, commit=False)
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
                    self._finish(conn, commit=True)
                    return False
                if who and str(row["worker"]) != who:
                    self._finish(conn, commit=True)
                    return False
                conn.execute(
                    "UPDATE swarm_claims SET lease_until = ?, updated_at = ? WHERE intent_id = ?",
                    (lease_until, stamp, key),
                )
                self._finish(conn, commit=True)
                return True
            except Exception:
                self._finish(conn, commit=False)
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
                self._finish(conn, commit=True)
            except Exception:
                self._finish(conn, commit=False)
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
                self._finish(conn, commit=True)
                return expired
            except Exception:
                self._finish(conn, commit=False)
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


def graph_facts(graph: Any, *, now: float | None = None) -> list[str]:
    """Return active fact/finding texts known in one exploration graph.

    Retracted and TTL-expired facts are excluded so a stale scout claim
    cannot keep unlocking dependent intents.
    """
    import time as _time

    stamp = _time.time() if now is None else float(now)
    facts: list[str] = []
    try:
        for kind in ("fact", "finding"):
            for node in graph.list(kind):
                meta = getattr(node, "meta", None) or {}
                state = str(getattr(node, "state", "") or "").lower()
                if state in ("retracted", "expired", "invalidated"):
                    continue
                if meta.get("retracted") or meta.get("negated") or meta.get("valid") is False:
                    continue
                expires = meta.get("expires_at") or meta.get("ttl_until")
                if expires is not None:
                    try:
                        if float(expires) <= stamp:
                            continue
                    except (TypeError, ValueError):
                        pass
                text = str(getattr(node, "text", "") or "").strip()
                if text:
                    facts.append(text)
    except Exception:
        return []
    return facts


def _requires(node: Any) -> list[str]:
    """Return normalized prerequisite predicates declared on one intent node."""
    meta = getattr(node, "meta", None) or {}
    raw = meta.get("requires")
    if raw in (None, ""):
        raw = meta.get("requires_facts")
    if raw in (None, ""):
        raw = meta.get("requires_predicates")
    if isinstance(raw, str):
        parts = [part.strip() for part in raw.split(",")]
    elif isinstance(raw, (list, tuple, set)):
        parts = [str(item).strip() for item in raw]
    else:
        return []
    return [part for part in parts if part]


def intent_eligibility(node: Any, facts: Sequence[str] | None = None) -> tuple[bool, list[str]]:
    """Return ``(eligible, missing)`` for one intent node against facts.

    An intent is claim-eligible when every predicate in its ``requires``
    metadata is satisfied by a known fact/finding text; intents without
    requirements are always eligible.
    """
    requires = _requires(node)
    if not requires:
        return True, []
    try:
        from modules.fact_gated_todolist import unmet_requirements

        missing = unmet_requirements(requires, facts or [])
    except Exception:
        return False, list(requires)
    return (not missing), missing


def eligible_intents(
    graph: Any,
    *,
    role: str = "",
    target: str = "",
    facts: Sequence[str] | None = None,
    include_blocked: bool = False,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Evaluate open intents against current graph facts.

    This is the event-driven eligibility surface: a scout fact landing in
    the graph makes the dependent intent eligible on the next evaluation,
    without the planner writing a new intent. Only the planner creates
    intents; workers claim what is already eligible.

    Args:
        graph: Task exploration graph.
        role: Optional role filter against intent ``meta.role``.
        target: Optional target filter against intent ``meta.target``.
        facts: Optional explicit facts; derived from the graph when omitted.
        include_blocked: Also return blocked intents with ``missing``.
        now: Injectable epoch seconds for fact TTL evaluation.

    Returns:
        List of ``{intent_id, text, family, target, command, role,
        missing}`` mappings in node-id order.
    """
    known = list(facts) if facts is not None else graph_facts(graph, now=now)
    try:
        nodes = list(graph.list("intent"))
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for node in nodes:
        if str(getattr(node, "state", "") or "") not in ("pending", "open"):
            continue
        meta = getattr(node, "meta", None) or {}
        node_role = str(meta.get("role", "") or "")
        node_target = str(meta.get("target", "") or "")
        if role and node_role and node_role.lower() != str(role).lower():
            continue
        if target and node_target and node_target.lower() != str(target).lower():
            continue
        ok, missing = intent_eligibility(node, known)
        if not ok and not include_blocked:
            continue
        out.append(
            {
                "intent_id": str(getattr(node, "node_id", "")),
                "text": str(getattr(node, "text", "") or "")[:240],
                "family": str(meta.get("family", "") or ""),
                "target": node_target or str(target or ""),
                "command": str(meta.get("command", "") or ""),
                "role": node_role or str(role or ""),
                "eligible": ok,
                "missing": missing,
            }
        )
    return out


def record_scout_fact(
    graph: Any,
    text: str,
    *,
    worker: str = "scout",
    target: str = "",
    role: str = "",
    ttl_sec: float = 0.0,
    now: float | None = None,
) -> dict[str, Any]:
    """Record or retract one scout fact and report newly eligible intents.

    A body prefixed with ``!``, ``-``, ``retract:`` or ``negate:`` marks
    matching facts retracted (un-claim) instead of adding a fact. A
    positive ``ttl_sec`` stores ``expires_at`` so stale service facts stop
    unlocking intents after the TTL.
    """
    import time as _time

    body = _clean(text, 800)
    node_id = 0
    retracted = 0
    stamp = _time.time() if now is None else float(now)
    lower = body.lower()
    retract_prefix = lower.startswith(("!", "retract:", "negate:"))
    if body:
        if retract_prefix:
            needle = body[1:].strip() if body.startswith("!") else body.split(":", 1)[1].strip()
            try:
                retracted = int(graph.retract_fact(needle) or 0)
            except Exception:
                retracted = 0
        else:
            try:
                existing = [n for n in graph.list("fact") if str(getattr(n, "text", "")) == body]
                meta = {"source": "swarm", "worker": worker, "target": target}
                try:
                    ttl = max(0.0, float(ttl_sec or 0.0))
                except (TypeError, ValueError):
                    ttl = 0.0
                if ttl > 0:
                    meta["ttl_sec"] = ttl
                    meta["expires_at"] = stamp + ttl
                node = existing[-1] if existing else graph.add_node("fact", body, state="done", meta=meta)
                node_id = int(getattr(node, "node_id", 0) or 0)
            except Exception:
                node_id = 0
    return {
        "fact_id": node_id,
        "retracted": retracted,
        "eligible": eligible_intents(graph, role=role, target=target, now=stamp),
    }


def claim_eligible(
    graph: Any,
    store: SwarmClaimStore | None = None,
    *,
    worker: str,
    role: str = "",
    target: str = "",
    ttl_sec: float = DEFAULT_LEASE_SEC,
    task_id: str | None = None,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Claim the first fact-eligible intent for one swarm worker.

    Eligibility is reevaluated from the graph's current facts every call, so
    a scout fact emitted between rounds makes the exploit intent claimable
    without any planner round-trip. Claims are still gated by the SQLite
    claim store (family/target dedupe and leases).
    """
    scope = str(task_id if task_id is not None else getattr(store, "task_id", "") or "")
    claims = store or SwarmClaimStore(scope)
    candidates = eligible_intents(graph, role=role, target=target)
    if not candidates:
        return None
    return claims.claim_next(candidates, worker=worker, role=role, ttl_sec=ttl_sec, task_id=scope, now=now)


SWARM_ENV = "LAZYOWN_SWARM_ENABLED"


def enabled(payload: Mapping[str, Any] | None = None) -> bool:
    """Return whether swarm mode is enabled (default false).

    Precedence: ``LAZYOWN_SWARM_ENABLED`` process override first (lets one
    campaign opt a run into swarm without mutating payload.json), then
    payload ``orchestrator.swarm.enabled`` / legacy ``loop_swarm_enabled``,
    then orchestrator YAML ``swarm.enabled`` as fallback.
    """
    env_override = os.environ.get(SWARM_ENV, "")
    if env_override:
        return env_override.strip().lower() in ("1", "true", "yes", "on")
    if payload is None:
        try:
            from core.config import load_payload

            payload = load_payload() or {}
        except Exception:
            payload = {}
    data = payload if isinstance(payload, Mapping) else {}
    section = data.get("orchestrator", {}).get("swarm") if isinstance(data.get("orchestrator"), Mapping) else None
    if isinstance(section, Mapping) and "enabled" in section:
        return bool(section.get("enabled"))
    if "loop_swarm_enabled" in data:
        return bool(data.get("loop_swarm_enabled"))
    try:
        from modules import orchestrator_config

        document = orchestrator_config._read_yaml()
        yaml_swarm = document.get("swarm") if isinstance(document, Mapping) else None
        if isinstance(yaml_swarm, Mapping):
            return bool(yaml_swarm.get("enabled", False))
    except Exception:
        pass
    return False


__all__ = [
    "DEFAULT_LEASE_SEC",
    "SCHEMA_SQL",
    "SwarmClaimStore",
    "claim_eligible",
    "eligible_intents",
    "enabled",
    "family_for",
    "graph_facts",
    "intent_eligibility",
    "record_scout_fact",
]

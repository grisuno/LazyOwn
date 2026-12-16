"""Skill usage ledger and capability-gap backlog.

Every explicit skill request is metered: a hit records the skill and caller, a
miss records the name the model wished existed. Gaps are aggregated from those
miss rows only, so the backlog is evidence-backed instead of inferred. Metering
is best effort and never turns into a failed skill invocation.
"""

from __future__ import annotations

from modules.loop.state_db import thread_connection

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS skill_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    skill TEXT NOT NULL,
    agent TEXT NOT NULL DEFAULT '',
    task_id TEXT NOT NULL DEFAULT '',
    intent_id INTEGER NOT NULL DEFAULT 0,
    found INTEGER NOT NULL DEFAULT 0,
    args_len INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_skill_usage_skill ON skill_usage(skill);
CREATE INDEX IF NOT EXISTS idx_skill_usage_found ON skill_usage(found);
"""

MAX_SKILL_NAME = 128
DEFAULT_LIMIT = 50
MAX_LIMIT = 500


def _clamp(limit: int) -> int:
    """Clamp a row limit into the accepted range."""
    try:
        return max(1, min(MAX_LIMIT, int(limit)))
    except (TypeError, ValueError):
        return DEFAULT_LIMIT


def record(
    skill: str,
    agent: str = "",
    task_id: str = "",
    intent_id: int = 0,
    found: bool = False,
    args_len: int = 0,
) -> bool:
    """Append one skill request row.

    Args:
        skill: Requested skill name (trimmed and capped).
        agent: Caller lane or worker name.
        task_id: Task that made the request.
        intent_id: Intent that made the request.
        found: Whether the skill resolved.
        args_len: Length of the caller's free-text arguments.

    Returns:
        True when the row was written; False on an empty name or storage error.
    """
    name = str(skill or "").strip()[:MAX_SKILL_NAME]
    if not name:
        return False
    try:
        conn = thread_connection()
        conn.executescript(SCHEMA_SQL)
        conn.execute(
            "INSERT INTO skill_usage (ts, skill, agent, task_id, intent_id, found, args_len) "
            "VALUES (strftime('%s','now'), ?, ?, ?, ?, ?, ?)",
            (
                name,
                str(agent or "")[:64],
                str(task_id or "")[:64],
                int(intent_id or 0),
                1 if found else 0,
                int(args_len or 0),
            ),
        )
        conn.commit()
        return True
    except Exception:
        return False


def rows(limit: int = DEFAULT_LIMIT) -> list[dict]:
    """Return recent skill requests, newest first."""
    size = _clamp(limit)
    try:
        conn = thread_connection()
        conn.executescript(SCHEMA_SQL)
        result = conn.execute(
            "SELECT ts, skill, agent, task_id, intent_id, found, args_len FROM skill_usage ORDER BY id DESC LIMIT ?",
            (size,),
        ).fetchall()
    except Exception:
        return []
    return [dict(row) for row in result]


def gaps(limit: int = DEFAULT_LIMIT) -> list[dict]:
    """Return unresolved skill names aggregated by caller.

    Args:
        limit: Maximum aggregate rows.

    Returns:
        Rows with ``skill``, ``agent``, ``misses`` and ``last_ts``, worst first.
    """
    size = _clamp(limit)
    try:
        conn = thread_connection()
        conn.executescript(SCHEMA_SQL)
        result = conn.execute(
            "SELECT skill, agent, COUNT(*) AS misses, MAX(ts) AS last_ts "
            "FROM skill_usage WHERE found = 0 GROUP BY skill, agent "
            "ORDER BY misses DESC, last_ts DESC LIMIT ?",
            (size,),
        ).fetchall()
    except Exception:
        return []
    return [dict(row) for row in result]


def summary() -> dict:
    """Return total calls and misses."""
    try:
        conn = thread_connection()
        conn.executescript(SCHEMA_SQL)
        row = conn.execute(
            "SELECT COUNT(*) AS calls, COALESCE(SUM(CASE WHEN found = 0 THEN 1 ELSE 0 END), 0) AS misses FROM skill_usage"
        ).fetchone()
    except Exception:
        return {"calls": 0, "misses": 0}
    return {"calls": int(row["calls"] or 0), "misses": int(row["misses"] or 0)}


def reset() -> int:
    """Delete every ledger row and return the removed count."""
    try:
        conn = thread_connection()
        conn.executescript(SCHEMA_SQL)
        cursor = conn.execute("DELETE FROM skill_usage")
        conn.commit()
        return int(cursor.rowcount or 0)
    except Exception:
        return 0

"""Per-call local-LLM runtime metrics in the shared loop SQLite database.

Rows are size/cost counters only (durations, token estimates, attempts,
fallback flags and bounded error classes), never prompt or target content.
Recording is best-effort and must never break a model call.
"""

from __future__ import annotations

import time

from modules.loop.state_db import thread_connection

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS llm_runtime (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    task_id TEXT NOT NULL DEFAULT '',
    lane TEXT NOT NULL DEFAULT '',
    member TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    ok INTEGER NOT NULL DEFAULT 0,
    elapsed_ms INTEGER NOT NULL DEFAULT 0,
    queue_ms INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 1,
    fallback INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_llm_runtime_task ON llm_runtime(task_id, ts);
"""


def _conn():
    conn = thread_connection()
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'llm_runtime'").fetchone()
    if not exists:
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    return conn


def enabled() -> bool:
    """Return whether local-model metrics recording is enabled."""
    try:
        from modules.local_llm_profile import resolve

        return bool(resolve().metrics_enabled)
    except Exception:
        return True


def record(
    *,
    task_id: str = "",
    lane: str = "",
    member: str = "",
    model: str = "",
    ok: bool = False,
    elapsed_ms: float = 0.0,
    queue_ms: float = 0.0,
    prompt_tokens: int = 0,
    output_tokens: int = 0,
    attempts: int = 1,
    fallback: bool = False,
    error: str = "",
) -> bool:
    """Append one runtime metric row; never raises.

    Returns:
        True when written, False when disabled or failed.
    """
    if not enabled():
        return False
    try:
        row = {
            "ts": time.time(),
            "task_id": str(task_id or "")[:120],
            "lane": str(lane or "")[:80],
            "member": str(member or "")[:120],
            "model": str(model or "")[:160],
            "ok": int(bool(ok)),
            "elapsed_ms": max(0, int(elapsed_ms or 0)),
            "queue_ms": max(0, int(queue_ms or 0)),
            "prompt_tokens": max(0, int(prompt_tokens or 0)),
            "output_tokens": max(0, int(output_tokens or 0)),
            "attempts": max(1, int(attempts or 1)),
            "fallback": int(bool(fallback)),
            "error": str(error or "")[:200],
        }
        conn = _conn()
        columns = list(row)
        conn.execute(
            f"INSERT INTO llm_runtime ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",  # nosec B608 - fixed table, internal columns
            tuple(row[column] for column in columns),
        )
        conn.commit()
        return True
    except Exception:
        return False


def summary(days: int = 30, task_id: str = "", top: int = 20) -> dict:
    """Aggregate runtime metrics by member and model.

    Args:
        days: Lookback window in days.
        task_id: Optional task filter.
        top: Maximum member groups.

    Returns:
        Mapping with enabled flag, totals and per-member rows including mean
        latency, call counts and token estimates.
    """
    cutoff = time.time() - max(1, int(days or 30)) * 86400
    try:
        conn = _conn()
        where = "ts >= ?"
        args: list[object] = [cutoff]
        if task_id:
            where += " AND task_id = ?"
            args.append(str(task_id))
        totals = conn.execute(
            "SELECT COUNT(*) AS calls, COALESCE(SUM(ok), 0) AS ok, "  # nosec B608 - fixed SQL, bound filters
            "COALESCE(SUM(elapsed_ms), 0) AS elapsed_ms, COALESCE(SUM(queue_ms), 0) AS queue_ms, "
            "COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens, COALESCE(SUM(output_tokens), 0) AS output_tokens, "
            "COALESCE(SUM(attempts), 0) AS attempts, COALESCE(SUM(fallback), 0) AS fallback "
            f"FROM llm_runtime WHERE {where}",
            tuple(args),
        ).fetchone()
        rows = conn.execute(
            "SELECT member, model, COUNT(*) AS calls, COALESCE(SUM(ok), 0) AS ok, "  # nosec B608 - fixed SQL, bound filters
            "COALESCE(SUM(elapsed_ms), 0) AS elapsed_ms, COALESCE(SUM(queue_ms), 0) AS queue_ms, "
            "COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens, COALESCE(SUM(output_tokens), 0) AS output_tokens, "
            "COALESCE(SUM(attempts), 0) AS attempts, COALESCE(SUM(fallback), 0) AS fallback "
            f"FROM llm_runtime WHERE {where} GROUP BY member, model "
            "ORDER BY calls DESC, member ASC LIMIT ?",
            (*args, max(1, int(top or 20))),
        ).fetchall()
        calls = int(totals["calls"] or 0)
        total = {
            "calls": calls,
            "ok": int(totals["ok"] or 0),
            "failed": max(0, calls - int(totals["ok"] or 0)),
            "elapsed_ms": int(totals["elapsed_ms"] or 0),
            "avg_ms": round((int(totals["elapsed_ms"] or 0) / calls), 1) if calls else 0.0,
            "queue_ms": int(totals["queue_ms"] or 0),
            "prompt_tokens": int(totals["prompt_tokens"] or 0),
            "output_tokens": int(totals["output_tokens"] or 0),
            "attempts": int(totals["attempts"] or 0),
            "fallback": int(totals["fallback"] or 0),
        }
        groups = []
        for row in rows:
            group_calls = int(row["calls"] or 0)
            groups.append(
                {
                    "member": str(row["member"] or ""),
                    "model": str(row["model"] or ""),
                    "calls": group_calls,
                    "ok": int(row["ok"] or 0),
                    "failed": max(0, group_calls - int(row["ok"] or 0)),
                    "elapsed_ms": int(row["elapsed_ms"] or 0),
                    "avg_ms": round((int(row["elapsed_ms"] or 0) / group_calls), 1) if group_calls else 0.0,
                    "queue_ms": int(row["queue_ms"] or 0),
                    "prompt_tokens": int(row["prompt_tokens"] or 0),
                    "output_tokens": int(row["output_tokens"] or 0),
                    "attempts": int(row["attempts"] or 0),
                    "fallback": int(row["fallback"] or 0),
                }
            )
        return {
            "enabled": enabled(),
            "days": days,
            "task_id": task_id,
            "totals": total,
            "by_member": groups,
        }
    except Exception:
        return {
            "enabled": enabled(),
            "days": days,
            "task_id": task_id,
            "totals": {
                "calls": 0,
                "ok": 0,
                "failed": 0,
                "elapsed_ms": 0,
                "avg_ms": 0.0,
                "queue_ms": 0,
                "prompt_tokens": 0,
                "output_tokens": 0,
                "attempts": 0,
                "fallback": 0,
            },
            "by_member": [],
        }


def reset(task_id: str = "") -> int:
    """Delete metric rows for one task or every task."""
    try:
        conn = _conn()
        if task_id:
            cur = conn.execute("DELETE FROM llm_runtime WHERE task_id = ?", (str(task_id),))
        else:
            cur = conn.execute("DELETE FROM llm_runtime")
        conn.commit()
        return int(cur.rowcount or 0)
    except Exception:
        return 0


__all__ = ["enabled", "record", "reset", "summary"]

"""Size-only LLM context telemetry.

Every row records how many bytes went into one model call and how they split
between the system prompt, tool schemas and message roles. No prompt, tool or
message content is stored: only lengths, counts and token usage, so the table
can be inspected or shared without leaking target data.

The table lives in the shared loop SQLite database. Recording never raises:
telemetry must not break a run.
"""

from __future__ import annotations

import json
import time

from modules.loop.state_db import thread_connection

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS llm_context (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    task_id TEXT NOT NULL DEFAULT '',
    lane TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    system_static_bytes INTEGER NOT NULL DEFAULT 0,
    system_dynamic_bytes INTEGER NOT NULL DEFAULT 0,
    tools_bytes INTEGER NOT NULL DEFAULT 0,
    tool_count INTEGER NOT NULL DEFAULT 0,
    messages_user_bytes INTEGER NOT NULL DEFAULT 0,
    messages_assistant_bytes INTEGER NOT NULL DEFAULT 0,
    messages_other_bytes INTEGER NOT NULL DEFAULT 0,
    tool_result_bytes INTEGER NOT NULL DEFAULT 0,
    last_message_bytes INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_llm_context_task ON llm_context(task_id, ts);
"""


def _conn():
    """Return the shared thread connection, creating the table when absent."""
    conn = thread_connection()
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'llm_context'").fetchone()
    if not exists:
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    return conn


def enabled() -> bool:
    """Return whether context telemetry is enabled."""
    try:
        from modules import orchestrator_config

        return bool(orchestrator_config.loop_intel_config("context_telemetry").get("enabled", False))
    except Exception:
        return False


def byte_size(value: object) -> int:
    """Return the UTF-8 byte length of a text or serialised value."""
    if value is None:
        return 0
    text = value if isinstance(value, str) else json.dumps(value, default=str, sort_keys=True)
    return len(text.encode("utf-8", "replace"))


def _content_text(content: object) -> str:
    """Flatten one message content value into comparable text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(item) for item in content)
    return "" if content is None else str(content)


def measure_messages(messages: list[dict] | None) -> dict:
    """Measure a message list by role and tool-result content.

    Args:
        messages: Chat messages with ``role`` and ``content``.

    Returns:
        Byte and count fields ready for :func:`record`.
    """
    out = {
        "messages_user_bytes": 0,
        "messages_assistant_bytes": 0,
        "messages_other_bytes": 0,
        "tool_result_bytes": 0,
        "last_message_bytes": 0,
    }
    rows = list(messages or [])
    for message in rows:
        role = str((message or {}).get("role", ""))
        size = byte_size(message)
        if role == "user":
            out["messages_user_bytes"] += size
        elif role == "assistant":
            out["messages_assistant_bytes"] += size
        else:
            out["messages_other_bytes"] += size
        content = (message or {}).get("content")
        if role == "tool" or (isinstance(content, list) and any("tool_result" in str(part) for part in content)):
            out["tool_result_bytes"] += byte_size(content)
    if rows:
        out["last_message_bytes"] = byte_size(rows[-1])
    return out


def measure_tools(tools: object) -> tuple[int, int]:
    """Return ``(bytes, count)`` for a tool list or mapping."""
    if isinstance(tools, dict):
        items = list(tools.values())
    elif isinstance(tools, (list, tuple)):
        items = list(tools)
    else:
        items = []
    if not items:
        return 0, 0
    return byte_size(items), len(items)


def record(
    task_id: str = "",
    lane: str = "",
    model: str = "",
    *,
    system_static: str | int = 0,
    system_dynamic: str | int = 0,
    tools: object = None,
    messages: list[dict] | None = None,
    prompt: str = "",
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
) -> bool:
    """Append one size-only telemetry row.

    Args:
        task_id: Task identifier.
        lane: Agent lane or call site.
        model: Model or member name when known.
        system_static: Stable system-prompt text or byte count.
        system_dynamic: Per-intent system-prompt text or byte count.
        tools: Tool list or mapping.
        messages: Message list.
        prompt: Single user prompt, counted as a user message.
        input_tokens: Provider input tokens.
        output_tokens: Provider output tokens.
        cache_read_tokens: Provider cache-read tokens.

    Returns:
        True when a row was written, False when telemetry is off or failed.
    """
    if not enabled():
        return False
    try:
        measured = measure_messages(messages)
        if prompt:
            measured["messages_user_bytes"] += byte_size(prompt)
            measured["last_message_bytes"] = byte_size(prompt) if not messages else measured["last_message_bytes"]
        tools_bytes, tool_count = measure_tools(tools)
        row = {
            "ts": time.time(),
            "task_id": str(task_id or ""),
            "lane": str(lane or "")[:80],
            "model": str(model or "")[:120],
            "system_static_bytes": system_static if isinstance(system_static, int) else byte_size(system_static),
            "system_dynamic_bytes": system_dynamic if isinstance(system_dynamic, int) else byte_size(system_dynamic),
            "tools_bytes": tools_bytes,
            "tool_count": tool_count,
            "input_tokens": max(0, int(input_tokens or 0)),
            "output_tokens": max(0, int(output_tokens or 0)),
            "cache_read_tokens": max(0, int(cache_read_tokens or 0)),
            **measured,
        }
        conn = _conn()
        columns = list(row)
        conn.execute(
            f"INSERT INTO llm_context ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",  # nosec B608 - fixed table, internal columns
            tuple(row[column] for column in columns),
        )
        conn.commit()
        return True
    except Exception:
        return False


_SUMMARY_COLUMNS = (
    "system_static_bytes",
    "system_dynamic_bytes",
    "tools_bytes",
    "messages_user_bytes",
    "messages_assistant_bytes",
    "messages_other_bytes",
    "tool_result_bytes",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
)


def summary(days: int = 30, task_id: str = "", top: int = 20) -> dict:
    """Aggregate telemetry by lane and model.

    Args:
        days: Lookback window in days.
        task_id: Optional task filter.
        top: Maximum groups returned.

    Returns:
        Mapping with ``enabled`` and ``by_lane_model`` rows sorted by input
        tokens.
    """
    cutoff = time.time() - max(1, int(days or 30)) * 86400
    try:
        conn = _conn()
        where = "ts >= ?"
        args: list[object] = [cutoff]
        if task_id:
            where += " AND task_id = ?"
            args.append(str(task_id))
        sums = ", ".join(f"COALESCE(SUM({column}), 0) AS {column}" for column in _SUMMARY_COLUMNS)
        rows = conn.execute(
            f"SELECT lane, model, COUNT(*) AS calls, {sums} FROM llm_context WHERE {where} "  # nosec B608 - fixed columns, bound filters
            "GROUP BY lane, model ORDER BY input_tokens DESC, calls DESC LIMIT ?",
            (*args, max(1, int(top or 20))),
        ).fetchall()
        groups = [
            {
                "lane": row["lane"],
                "model": row["model"],
                "calls": int(row["calls"]),
                **{column: int(row[column]) for column in _SUMMARY_COLUMNS},
            }
            for row in rows
        ]
        return {"enabled": enabled(), "days": days, "task_id": task_id, "by_lane_model": groups}
    except Exception:
        return {"enabled": enabled(), "days": days, "task_id": task_id, "by_lane_model": []}


def reset(task_id: str = "") -> int:
    """Delete telemetry rows for one task or all tasks.

    Args:
        task_id: Task to clear; empty deletes every row.

    Returns:
        Number of rows deleted, or 0 on failure.
    """
    try:
        conn = _conn()
        if task_id:
            cur = conn.execute("DELETE FROM llm_context WHERE task_id = ?", (str(task_id),))
        else:
            cur = conn.execute("DELETE FROM llm_context")
        conn.commit()
        return int(cur.rowcount or 0)
    except Exception:
        return 0

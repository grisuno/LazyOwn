"""Validation for a planner's declared wait.

A wait says every remaining useful step depends on existing prerequisites. It
is not goal completion and it is not a place to park a round because nothing
obvious came to mind. The validator accepts only same-task work that is still
in play (an active intent) or a confirmed blocked fact with evidence, and it
requires a reason plus a revisit condition.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

MAX_PREREQUISITES = 32
WAITABLE_INTENT_STATES = frozenset({"pending", "open", "running", "paused", "blocked", "exhausted"})
READY_INTENT_STATES = frozenset({"pending", "open"})
BLOCKED_INTENT_STATES = frozenset({"blocked", "exhausted"})
BLOCKED_FACT_STATES = frozenset({"blocked", "exhausted"})
BLOCKER_REASON_KEYS = ("reason", "blocked_reason", "blocker", "evidence")


def _int_ids(raw) -> list[int]:
    """Return positive integer ids in order, duplicates preserved."""
    out: list[int] = []
    for value in raw or []:
        try:
            node_id = int(value)
        except (TypeError, ValueError):
            continue
        if node_id > 0:
            out.append(node_id)
    return out


def _ids(raw) -> list[int]:
    """Return unique positive integer ids in order."""
    out: list[int] = []
    for node_id in _int_ids(raw):
        if node_id not in out:
            out.append(node_id)
    return out


def _not_before(node) -> float | None:
    """Return the node's scheduled epoch seconds, or None when unscheduled."""
    raw = (getattr(node, "meta", {}) or {}).get("not_before")
    if raw in (None, ""):
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        pass
    try:
        parsed = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def _blocker_reason(node) -> str:
    """Return the recorded blocker text of a blocked node."""
    meta = getattr(node, "meta", {}) or {}
    for key in BLOCKER_REASON_KEYS:
        text = str(meta.get(key, "") or "").strip()
        if text:
            return text
    return ""


def next_wake(graph, prerequisite_ids, now: float | None = None) -> str:
    """Return the earliest future prerequisite due time as ISO text, or "".

    Args:
        graph: Task exploration graph with ``get(id)``.
        prerequisite_ids: Nodes the remaining work depends on.
        now: Epoch seconds to compare against; defaults to the current time.

    Returns:
        ISO-8601 UTC timestamp of the earliest future ``not_before``, or an
        empty string when nothing is scheduled ahead.
    """
    current = time.time() if now is None else float(now)
    due: list[float] = []
    for node_id in _ids(prerequisite_ids):
        node = graph.get(node_id)
        when = _not_before(node) if node is not None else None
        if when is not None and when > current:
            due.append(when)
    if not due:
        return ""
    return datetime.fromtimestamp(min(due), tz=UTC).isoformat(timespec="seconds")


def validate(graph, prerequisite_ids, reason: str, revisit_condition: str = "", now: float | None = None) -> str:
    """Return a refusal, or an empty string when the wait is valid.

    A prerequisite is legitimate work-in-wait only when it is a running or
    paused intent, a ready intent scheduled in the future, a blocked intent
    with a recorded reason, or a blocked fact with evidence and a revisit
    condition.

    Args:
        graph: Task exploration graph with ``get(id)``.
        prerequisite_ids: Nodes the remaining work depends on.
        reason: Why no independent authorized step can run now.
        revisit_condition: What change should wake the planner.
        now: Epoch seconds to compare against; defaults to the current time.

    Returns:
        A model-facing refusal, empty when valid.
    """
    current = time.time() if now is None else float(now)
    body = str(reason or "").strip()
    if not body:
        return "rejected: a planning wait needs a reason"
    ids = _int_ids(prerequisite_ids)
    if not ids:
        return "rejected: cite at least one existing prerequisite id"
    if len(ids) > MAX_PREREQUISITES:
        return f"rejected: at most {MAX_PREREQUISITES} prerequisites per wait"
    seen: set[int] = set()
    for node_id in ids:
        if node_id in seen:
            return f"rejected: duplicate prerequisite #{node_id}"
        seen.add(node_id)
    problems: list[str] = []
    for node_id in ids:
        node = graph.get(node_id)
        if node is None:
            problems.append(f"#{node_id} does not exist")
            continue
        kind = str(getattr(node, "kind", ""))
        state = str(getattr(node, "state", ""))
        meta = getattr(node, "meta", {}) or {}
        if kind == "intent":
            if state in READY_INTENT_STATES:
                when = _not_before(node)
                if when is None:
                    problems.append(f"intent #{node_id} is {state} and ready to run, not future work")
                elif when <= current:
                    problems.append(f"intent #{node_id} is due, not future work")
            elif state in BLOCKED_INTENT_STATES:
                if not _blocker_reason(node):
                    problems.append(f"intent #{node_id} is {state} without a recorded blocker reason")
            elif state not in WAITABLE_INTENT_STATES:
                problems.append(f"intent #{node_id} is {state}, not in play")
            continue
        if kind == "fact":
            if state not in BLOCKED_FACT_STATES:
                problems.append(f"fact #{node_id} is {state}, not a confirmed blocker")
            elif not str(meta.get("evidence", "")).strip():
                problems.append(f"fact #{node_id} has no captured evidence")
            elif not str(meta.get("revisit_condition") or meta.get("revisit") or "").strip():
                problems.append(f"fact #{node_id} has no revisit condition")
            continue
        problems.append(f"#{node_id} is a {kind or 'node'}, not a waitable intent or blocked fact")
    if problems:
        return (
            "rejected: "
            + "; ".join(problems)
            + ". Cite scheduled or blocked intents, or confirmed blocked facts with evidence and a revisit condition"
        )
    if not str(revisit_condition or "").strip():
        return "rejected: state what change should wake the planner (revisit_condition)"
    return ""

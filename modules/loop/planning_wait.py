"""Validation for a planner's declared wait.

A wait says every remaining useful step depends on existing prerequisites. It
is not goal completion and it is not a place to park a round because nothing
obvious came to mind. The validator accepts only same-task work that is still
in play (an active intent) or a confirmed blocked fact with evidence, and it
requires a reason plus a revisit condition.
"""

from __future__ import annotations

MAX_PREREQUISITES = 32
WAITABLE_INTENT_STATES = frozenset({"pending", "open", "running", "paused", "blocked", "exhausted"})
BLOCKED_FACT_STATES = frozenset({"blocked", "exhausted"})


def _ids(raw) -> list[int]:
    """Return unique positive integer ids in order."""
    out: list[int] = []
    for value in raw or []:
        try:
            node_id = int(value)
        except (TypeError, ValueError):
            continue
        if node_id > 0 and node_id not in out:
            out.append(node_id)
    return out


def validate(graph, prerequisite_ids, reason: str, revisit_condition: str = "") -> str:
    """Return a refusal, or an empty string when the wait is valid.

    Args:
        graph: Task exploration graph with ``get(id)``.
        prerequisite_ids: Nodes the remaining work depends on.
        reason: Why no independent authorized step can run now.
        revisit_condition: What change should wake the planner.

    Returns:
        A model-facing refusal, empty when valid.
    """
    body = str(reason or "").strip()
    if not body:
        return "rejected: a planning wait needs a reason"
    ids = _ids(prerequisite_ids)
    if not ids:
        return "rejected: cite at least one existing prerequisite id"
    if len(ids) > MAX_PREREQUISITES:
        return f"rejected: at most {MAX_PREREQUISITES} prerequisites per wait"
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
            if state not in WAITABLE_INTENT_STATES:
                problems.append(f"intent #{node_id} is {state}, not in play")
            continue
        if kind == "fact":
            if state not in BLOCKED_FACT_STATES:
                problems.append(f"fact #{node_id} is {state}, not a confirmed blocker")
            elif not str(meta.get("evidence", "")).strip():
                problems.append(f"fact #{node_id} has no captured evidence")
            continue
        problems.append(f"#{node_id} is a {kind or 'node'}, not a waitable intent or blocked fact")
    if problems:
        return (
            "rejected: "
            + "; ".join(problems)
            + ". Cite same-task in-play intents or confirmed blocked facts with evidence"
        )
    if not str(revisit_condition or "").strip():
        return "rejected: state what change should wake the planner (revisit_condition)"
    return ""

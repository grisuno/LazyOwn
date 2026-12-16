"""Shared shaping for the worker-trace tools on both agent lanes.

One home for the trace contracts ARTEX documents: the executed-intent index,
the three get_worker_trace usages (summary flow, keyword filter, capped full
step details) and the compact keyword hits that keep their work attribution.
The planner and worker closures stay thin wrappers over these functions.
"""

from __future__ import annotations

EXECUTED_STATES = frozenset({"running", "done", "exhausted", "blocked", "stopped", "timeout", "failed"})
MAX_DETAIL_STEPS = 5
DEFAULT_LIST_LIMIT = 50
MAX_LIST_LIMIT = 100
MAX_HITS = 50


def trace_view(activity, intent_id: int, q: str = "", step_ids=None, limit: int = 50) -> dict:
    """Return a summary flow, a keyword filter or capped full step details.

    Args:
        activity: Activity log exposing ``trace(intent_id, query, step_id, limit)``.
        intent_id: Intent (work) whose process is read.
        q: Keyword filter over summary and full output.
        step_ids: 1-based step positions to fetch in full; at most 5.
        limit: Cap for the summary flow.

    Returns:
        The activity trace, or a detail payload with returned/omitted ids.

    Raises:
        ValueError: The intent id is missing.
        KeyError: A requested step does not exist.
    """
    if int(intent_id or 0) <= 0:
        raise ValueError("intent_id is required")
    ids: list[int] = []
    for raw in step_ids or []:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value > 0 and value not in ids:
            ids.append(value)
    omitted = ids[MAX_DETAIL_STEPS:]
    ids = ids[:MAX_DETAIL_STEPS]
    if ids:
        steps = [activity.trace(intent_id, step_id=step)["step"] for step in ids]
        payload = {"intent_id": int(intent_id), "steps": steps, "returned_step_ids": ids}
        if omitted:
            payload["omitted_step_ids"] = omitted
            payload["notice"] = (
                f"At most {MAX_DETAIL_STEPS} steps' full content per call; this call returned {ids}; "
                f"call again with the omitted ids: {omitted}"
            )
        return payload
    return activity.trace(intent_id, query=q, limit=limit)


def executed_works(graph, q: str = "", limit: int = DEFAULT_LIST_LIMIT) -> dict:
    """List intents that have run, with state and summary.

    Args:
        graph: Exploration graph.
        q: Optional summary keyword.
        limit: Return cap, clamped to the documented maximum.

    Returns:
        ``{"works": [{"intent_id", "summary", "state"}]}``.
    """
    cap = max(1, min(MAX_LIST_LIMIT, int(limit or DEFAULT_LIST_LIMIT)))
    needle = str(q or "").strip().lower()
    rows: list[dict] = []
    for node in graph.list("intent"):
        if str(getattr(node, "state", "")) not in EXECUTED_STATES:
            continue
        text = str(getattr(node, "text", "") or "")
        if needle and needle not in text.lower():
            continue
        rows.append({"intent_id": node.node_id, "summary": text[:160], "state": node.state})
        if len(rows) >= cap:
            break
    return {"works": rows}


def compact_hits(hits, limit: int = 20) -> list[dict]:
    """Keep work attribution on keyword hits and bound the output.

    Args:
        hits: Activity records carrying intent attribution.
        limit: Return cap, clamped to :data:`MAX_HITS`.

    Returns:
        Compact hit mappings.
    """
    cap = max(1, min(MAX_HITS, int(limit or 20)))
    return [
        {
            "intent_id": hit.get("intent_id", 0),
            "step": hit.get("step", 0),
            "worker": hit.get("worker", ""),
            "kind": hit.get("kind", ""),
            "text": str(hit.get("text", ""))[:240],
        }
        for hit in list(hits)[:cap]
    ]

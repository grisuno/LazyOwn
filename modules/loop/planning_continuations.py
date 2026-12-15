"""Older incomplete planning checkpoints for the planner's focus window.

The planner sees the newest graph situation in its prompt, but a checkpoint or
blocker recorded many rounds ago can still be the reason a goal is stuck.
This module projects those older nodes as bounded candidates with pagination;
a candidate is a reminder to read the evidence, never proof that work remains.
"""

from __future__ import annotations

from modules.loop.intent_text import direction_fingerprint

CANDIDATE_KINDS = frozenset({"intent", "hint", "fact"})
INCOMPLETE_STATES = frozenset({"pending", "open", "running", "paused", "blocked", "exhausted"})
META_KEYS = ("checkpoint", "revisit_condition", "test_dimension", "supersedes", "outcome", "blocker")
TEXT_LIMITS = {"summary": 200, "checkpoint": 800, "revisit_condition": 400, "test_dimension": 200, "outcome": 300}
DEFAULT_LIMIT = 10
MAX_LIMIT = 50


def _covered(graph) -> set[int]:
    """Return node ids already referenced by an in-flight intent."""
    covered: set[int] = set()
    for node in graph.list("intent"):
        if str(node.state) not in ("pending", "open", "running"):
            continue
        meta = node.meta or {}
        for raw in meta.get("parent_ids", []) or []:
            try:
                covered.add(int(raw))
            except (TypeError, ValueError):
                continue
        covered.add(int(node.node_id))
    return covered


def _candidate(node) -> dict:
    """Project one node into a bounded continuation row."""
    meta = dict(node.meta or {})
    row = {
        "id": int(node.node_id),
        "kind": str(node.kind),
        "state": str(node.state),
        "summary": str(node.text or "")[: TEXT_LIMITS["summary"]],
    }
    for key in META_KEYS:
        value = meta.get(key)
        if value in (None, "", [], {}):
            continue
        limit = TEXT_LIMITS.get(key, 200)
        row[key] = str(value)[:limit]
    return row


def _matches(node, query: str) -> bool:
    """Return whether a node carries the query text."""
    needle = str(query or "").strip().lower()
    if not needle:
        return True
    body = f"{node.text or ''} {' '.join(str(v) for v in (node.meta or {}).values())}".lower()
    return needle in body


def candidates(graph, before: int = 0, limit: int = DEFAULT_LIMIT, query: str = "") -> dict:
    """Return one page of older incomplete planning continuations.

    Args:
        graph: Exploration graph.
        before: Return nodes with id strictly below this value (0 starts at
            the newest).
        limit: Page size, clamped to 1..50.
        query: Optional case-insensitive text filter.

    Returns:
        Mapping with ``candidates``, ``total``, ``has_more`` and an
        instruction; ``next_before`` is present when another page exists.
    """
    size = max(1, min(MAX_LIMIT, int(limit or DEFAULT_LIMIT)))
    covered = _covered(graph)
    rows: list[dict] = []
    for node in graph.list():
        if int(node.node_id) >= int(before or 0) and int(before or 0) > 0:
            continue
        if node.node_id in covered or node.kind not in CANDIDATE_KINDS:
            continue
        meta = node.meta or {}
        has_checkpoint = any(meta.get(key) not in (None, "", [], {}) for key in META_KEYS)
        if str(node.state) not in INCOMPLETE_STATES and not has_checkpoint:
            continue
        if direction_fingerprint(node.text) in ("", "#"):
            continue
        if not _matches(node, query):
            continue
        rows.append(_candidate(node))
    rows.sort(key=lambda row: row["id"], reverse=True)
    total = len(rows)
    page = rows[:size]
    out = {
        "candidates": page,
        "total": total,
        "has_more": total > len(page),
        "instruction": (
            "Older incomplete checkpoints/blockers across the graph. Read the relevant evidence and "
            "check open goals and newer results before acting; a candidate is not proof that work remains."
        ),
    }
    if page and total > len(page):
        out["next_before"] = page[-1]["id"]
    return out

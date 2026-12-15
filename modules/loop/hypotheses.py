"""Planner hypothesis ledger with explicit close and reopen evidence.

A hypothesis is a testable direction the planner is pursuing. Closing one
requires a reason; reopening a closed one requires both the new evidence and
why the old close reason no longer holds. Intent dispatch consults the ledger
so a variant of a closed hypothesis cannot be queued by accident.
"""

from __future__ import annotations

import json

from modules.loop.intent_text import direction_fingerprint

STATUSES = ("open", "closed")
DEFAULT_STATUS = "open"
MAX_TEXT = 300
MAX_REASON = 500


def _scrub(value: object, limit: int = MAX_REASON) -> str:
    """Mask secrets, collapse whitespace and bound one stored field."""
    try:
        from modules.loop.graph import scrub_secrets

        text = scrub_secrets(str(value or ""))
    except Exception:
        text = str(value or "")
    return " ".join(text.split())[:limit]


def _meta(node) -> dict:
    """Return one hypothesis node's metadata as a plain mapping."""
    return dict(getattr(node, "meta", {}) or {})


def node_payload(node) -> dict:
    """Return the normalised payload of one hypothesis node.

    Args:
        node: Exploration node (or any object with ``node_id``, ``state`` and
            ``meta``).

    Returns:
        Mapping with ``id``, ``status``, ``hypothesis`` and optional direction
        and lifecycle fields. Legacy nodes without a status derive it from the
        node state.
    """
    meta = _meta(node)
    status = str(meta.get("status", "") or "").lower()
    if status not in STATUSES:
        status = "closed" if str(getattr(node, "state", "")) == "closed" else DEFAULT_STATUS
    payload = {
        "id": int(getattr(node, "node_id", 0) or 0),
        "status": status,
        "hypothesis": str(meta.get("hypothesis") or getattr(node, "text", ""))[:MAX_TEXT],
    }
    for key in ("direction", "close_reason", "new_evidence", "reopen_reason"):
        value = str(meta.get(key, "") or "").strip()
        if value:
            payload[key] = value[:MAX_REASON]
    return payload


def overview(graph) -> tuple[list[dict], list[dict]]:
    """Return ``(open_hypotheses, closed_hypotheses)`` for one task graph.

    Args:
        graph: Exploration graph.

    Returns:
        Two lists of compact payloads, ordered by node id.
    """
    open_rows: list[dict] = []
    closed_rows: list[dict] = []
    for node in graph.list("hypothesis"):
        payload = node_payload(node)
        (closed_rows if payload["status"] == "closed" else open_rows).append(payload)
    return open_rows, closed_rows


def _match(graph, text: str, node_id: int = 0):
    """Return the hypothesis node a direction refers to, or ``None``."""
    wanted = int(node_id or 0)
    fingerprint = direction_fingerprint(text)
    for node in graph.list("hypothesis"):
        if wanted and node.node_id == wanted:
            return node
        if not fingerprint:
            continue
        payload = node_payload(node)
        other = direction_fingerprint(payload.get("direction") or payload["hypothesis"])
        if other and other == fingerprint:
            return node
    return None


def upsert(
    graph,
    text: str = "",
    status: str = DEFAULT_STATUS,
    *,
    node_id: int = 0,
    direction: str = "",
    close_reason: str = "",
    new_evidence: str = "",
    reopen_reason: str = "",
    activity=None,
) -> dict:
    """Create, close or reopen one hypothesis.

    Args:
        graph: Exploration graph.
        text: Hypothesis statement (required when creating).
        status: ``open`` or ``closed``.
        node_id: Existing hypothesis id to update.
        direction: Optional normalised direction used for variant matching.
        close_reason: Required when closing.
        new_evidence: Required together with ``reopen_reason`` to reopen.
        reopen_reason: Why the previous close reason no longer holds.
        activity: Optional activity log for planner-visible records.

    Returns:
        Mapping with ``id``, ``status`` and the stored hypothesis fields.

    Raises:
        ValueError: When the requested transition lacks required evidence.
    """
    wanted_status = str(status or DEFAULT_STATUS).strip().lower()
    if wanted_status not in STATUSES:
        raise ValueError("status must be open or closed")
    body = _scrub(text, MAX_TEXT)
    reason = _scrub(close_reason)
    evidence = _scrub(new_evidence)
    reopen = _scrub(reopen_reason)
    target = _match(graph, body or direction, node_id)
    if target is not None:
        payload = node_payload(target)
        if payload["status"] == "closed" and wanted_status == "open":
            if not evidence or not reopen:
                raise ValueError("reopening a closed hypothesis requires both new_evidence and reopen_reason")
            payload["new_evidence"] = evidence
            payload["reopen_reason"] = reopen
        if wanted_status == "closed" and not reason:
            raise ValueError("close_reason is required when closing a hypothesis")
        if body:
            payload["hypothesis"] = body
        if direction:
            payload["direction"] = _scrub(direction)
        if wanted_status == "closed":
            payload["close_reason"] = reason
        payload["status"] = wanted_status
        payload.pop("id", None)
        target.meta = {**(target.meta or {}), **payload}
        target.state = wanted_status
        graph.persist()
        if activity is not None:
            activity.emit(
                "planner",
                "hypothesis",
                f"#{target.node_id} [{wanted_status}] {payload['hypothesis'][:160]}",
                intent_id=target.node_id,
            )
        return payload

    if wanted_status == "closed":
        raise ValueError("hypothesis is required when creating a new hypothesis")
    if not body:
        raise ValueError("hypothesis is required when creating a new hypothesis")
    node = graph.add_node(
        "hypothesis",
        body,
        state=wanted_status,
        meta={
            "source": "planner",
            "status": wanted_status,
            "hypothesis": body,
            **({"direction": _scrub(direction)} if direction else {}),
        },
    )
    if activity is not None:
        activity.emit(
            "planner",
            "hypothesis",
            f"#{node.node_id} [{wanted_status}] {body[:160]}",
            intent_id=node.node_id,
        )
    return node_payload(node)


def guard_intent(
    graph, summary: str, *, hypothesis_id: int = 0, new_evidence: str = "", reopen_reason: str = ""
) -> str:
    """Return a refusal message when an intent revives a closed hypothesis.

    A matching closed hypothesis is reopened in place when both the new
    evidence and the reopen reason are supplied.

    Args:
        graph: Exploration graph.
        summary: Candidate intent summary.
        hypothesis_id: Optional explicit hypothesis id.
        new_evidence: Fresh fact/finding summary.
        reopen_reason: Why the close reason no longer holds.

    Returns:
        Empty string when allowed, otherwise the model-facing refusal.

    Raises:
        ValueError: Never; store failures fail open.
    """
    try:
        node = _match(graph, summary, hypothesis_id)
        if node is None:
            return ""
        payload = node_payload(node)
        if payload["status"] != "closed":
            return ""
        evidence = _scrub(new_evidence)
        reason = _scrub(reopen_reason)
        if not evidence or not reason:
            return (
                f"hypothesis #{node.node_id} is closed ({payload.get('close_reason', 'no reason')}): "
                "variants of a closed hypothesis are blocked unless both new_evidence and reopen_reason are provided"
            )
        payload.update({"status": "open", "new_evidence": evidence[:MAX_REASON], "reopen_reason": reason[:MAX_REASON]})
        payload.pop("id", None)
        node.meta = {**(node.meta or {}), **payload}
        node.state = "open"
        graph.persist()
        return ""
    except Exception:
        return ""


def render_block(graph, limit: int = 8) -> str:
    """Render open and closed hypotheses as a bounded planner prompt block.

    Args:
        graph: Exploration graph.
        limit: Maximum rows per group.

    Returns:
        Prompt text, or an empty string when the ledger is empty.
    """
    open_rows, closed_rows = overview(graph)
    if not open_rows and not closed_rows:
        return ""
    lines = ["[Hypotheses]"]
    if open_rows:
        lines.append("open: " + " | ".join(f"#{row['id']} {row['hypothesis'][:120]}" for row in open_rows[-limit:]))
    if closed_rows:
        lines.append(
            "closed (do not re-test without new evidence): "
            + " | ".join(
                f"#{row['id']} {row['hypothesis'][:100]} ({row.get('close_reason', '')[:80]})"
                for row in closed_rows[-limit:]
            )
        )
    return "\n".join(lines)


def as_json(rows) -> str:
    """Serialise compact hypothesis rows for a model-facing tool result."""
    return json.dumps(rows, default=str)[:3000]

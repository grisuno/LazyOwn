"""Exploitation capability ledger for the planner.

A capability is a power obtained over the target (an actor can now do an
action on an object), not a permission granted to the agent. Entries are fact
nodes with a ``capability`` subtype so they reuse fact provenance, anchors and
cold compaction. Held capabilities without a proving id or traffic reference
stay unverified and never satisfy a goal.
"""

from __future__ import annotations

import json

STATUSES = ("held", "required", "closed")
CONFIDENCES = ("observed", "inferred")
MAX_FIELD = 300


def _scrub(value: object, limit: int = MAX_FIELD) -> str:
    """Mask secrets, collapse whitespace and bound one stored field."""
    try:
        from modules.loop.graph import scrub_secrets

        text = scrub_secrets(str(value or ""))
    except Exception:
        text = str(value or "")
    return " ".join(text.split())[:limit]


def _meta(node) -> dict:
    """Return one node's metadata mapping."""
    return dict(getattr(node, "meta", {}) or {})


def is_capability(node) -> bool:
    """Return whether a node is a capability ledger entry."""
    return str(_meta(node).get("subtype", "")) == "capability"


def node_payload(node) -> dict:
    """Return the compact payload of one capability node."""
    meta = _meta(node)
    return {
        "id": int(getattr(node, "node_id", 0) or 0),
        "status": str(meta.get("status", "held") or "held"),
        "holder": str(meta.get("holder", "")),
        "verb": str(meta.get("verb", "")),
        "object": str(meta.get("object", "")),
        "confidence": str(meta.get("confidence", "")),
        "verified": bool(meta.get("verified", False)),
        **({"precondition": str(meta["precondition"])} if meta.get("precondition") else {}),
        **({"close_reason": str(meta["close_reason"])} if meta.get("close_reason") else {}),
    }


def _coerce_ids(raw_ids) -> list[int]:
    """Return unique positive integers from a model-supplied id list."""
    out: list[int] = []
    for raw in raw_ids or []:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value > 0 and value not in out:
            out.append(value)
    return out


def _valid_ids(graph, raw_ids) -> list[int]:
    """Return existing node ids from a model-supplied id list."""
    valid: list[int] = []
    for raw in raw_ids or []:
        try:
            node_id = int(raw)
        except (TypeError, ValueError):
            continue
        if node_id <= 0 or graph.get(node_id) is None:
            continue
        if node_id not in valid:
            valid.append(node_id)
    return valid


def record(
    graph,
    *,
    status: str = "held",
    holder: str = "",
    verb: str = "",
    obj: str = "",
    evidence: str = "",
    confidence: str = "",
    proving_ids=None,
    asset_ids=None,
    traffic_refs=None,
    close_reason: str = "",
    precondition: str = "",
    intent_id: int = 0,
    activity=None,
) -> dict:
    """Append one capability entry.

    Args:
        graph: Exploration graph.
        status: ``held``, ``required`` or ``closed``.
        holder: Actor or principal holding or needing the capability.
        verb: Action verb.
        obj: Target object or resource.
        evidence: Mandatory observed evidence or goal requirement.
        confidence: Mandatory ``observed`` or ``inferred``.
        proving_ids: Existing fact/finding node ids that prove the capability.
        asset_ids: Assets to anchor.
        traffic_refs: Proving traffic ids.
        close_reason: Required when closing.
        precondition: Optional precondition.
        intent_id: Intent that produced the entry.
        activity: Optional activity log.

    Returns:
        Mapping with ``id``, ``status``, ``verified``, ``holder``, ``verb`` and
        ``object``.

    Raises:
        ValueError: When a required field is missing or invalid.
    """
    wanted = str(status or "held").strip().lower()
    if wanted not in STATUSES:
        raise ValueError("status must be held, required, or closed")
    actor = _scrub(holder)
    action = _scrub(verb)
    target = _scrub(obj)
    proof = _scrub(evidence)
    level = str(confidence or "").strip().lower()
    if not actor or not action or not target:
        raise ValueError("holder, verb, and object are required")
    if not proof or not level:
        raise ValueError("evidence and confidence are mandatory on a capability")
    if level not in CONFIDENCES:
        raise ValueError("confidence must be observed or inferred")
    reason = _scrub(close_reason)
    if wanted == "closed" and not reason:
        raise ValueError("close_reason is required when status=closed")
    proving = _valid_ids(graph, proving_ids)
    traffic = [_scrub(item, 200) for item in (traffic_refs or []) if str(item).strip()]
    verified = wanted == "held" and bool(proving or traffic)
    meta = {
        "subtype": "capability",
        "status": wanted,
        "holder": actor,
        "verb": action,
        "object": target,
        "evidence": proof,
        "confidence": level,
        "verified": verified,
        "intent": int(intent_id or 0),
    }
    if precondition:
        meta["precondition"] = _scrub(precondition)
    if wanted == "closed":
        meta["close_reason"] = reason
    if proving:
        meta["proving_ids"] = proving
    if traffic:
        meta["traffic_refs"] = traffic
    text = f"capability {wanted}: {actor} can {action} {target} ({level}{', verified' if verified else ''})"
    node = graph.add_node("fact", text, state="done", meta=meta)
    for asset_id in _coerce_ids(asset_ids):
        graph.anchor(node.node_id, asset_id)
    for proof_id in proving:
        graph.add_edge(proof_id, node.node_id, "derived_from")
    if activity is not None:
        activity.emit(
            "planner",
            "capability",
            f"#{node.node_id} [{wanted}] {actor} {action} {target}",
            intent_id=intent_id or node.node_id,
        )
    return {
        "id": node.node_id,
        "status": wanted,
        "verified": verified,
        "holder": actor,
        "verb": action,
        "object": target,
    }


def overview(graph) -> dict[str, list[dict]]:
    """Group every capability entry by status.

    Args:
        graph: Exploration graph.

    Returns:
        ``{"held": [...], "required": [...], "closed": [...]}``.
    """
    rows: dict[str, list[dict]] = {"held": [], "required": [], "closed": []}
    for node in graph.list("fact"):
        if not is_capability(node):
            continue
        payload = node_payload(node)
        rows[payload["status"] if payload["status"] in rows else "held"].append(payload)
    return rows


def closed_ids(graph) -> dict[int, dict]:
    """Return closed capability entries keyed by node id."""
    return {row["id"]: row for row in overview(graph)["closed"]}


def render_block(graph, limit: int = 8) -> str:
    """Render the capability ledger as a bounded planner prompt block."""
    rows = overview(graph)
    if not any(rows.values()):
        return ""
    lines = ["[Capabilities]"]
    for status in ("held", "required", "closed"):
        entries = rows[status]
        if not entries:
            continue
        lines.append(
            f"{status}: "
            + " | ".join(
                f"#{row['id']} {row['holder']} {row['verb']} {row['object']}"
                + (" (verified)" if row["verified"] else "")
                + (f" ({row['close_reason']})" if row.get("close_reason") else "")
                for row in entries[-limit:]
            )
        )
    return "\n".join(lines)


def as_json(rows) -> str:
    """Serialise capability rows for a model-facing tool result."""
    return json.dumps(rows, default=str)[:3000]

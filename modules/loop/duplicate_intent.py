"""In-flight intent dedupe by direction fingerprint plus target or lineage.

Two intents are the same direction when their fingerprints match. A
fingerprint alone never refuses work: it collapses digits, so two probes of
different hosts look alike. The direction is only refused when the two sides
also share a bound asset, share an upstream parent, or neither binds any asset
at all.
"""

from __future__ import annotations

from modules.loop.intent_text import direction_fingerprint

IN_FLIGHT_STATES = frozenset({"pending", "open", "running", "paused"})


def in_flight(node) -> bool:
    """Return whether a node is queued, executing or resumable."""
    return str(getattr(node, "state", "")) in IN_FLIGHT_STATES


def intent_assets(node) -> list[int]:
    """Return the asset ids bound to an intent node."""
    meta = getattr(node, "meta", {}) or {}
    raw_values = meta.get("asset_ids")
    if raw_values is None:
        raw_values = meta.get("target_ids")
    if raw_values is None:
        raw_values = meta.get("target_id")
    if raw_values is None:
        return []
    if not isinstance(raw_values, (list, tuple, set)):
        raw_values = [raw_values]
    out: list[int] = []
    for raw in raw_values:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value not in out:
            out.append(value)
    return out


def intent_parents(node, graph=None) -> list[int]:
    """Return an intent's upstream ids from metadata or graph edges."""
    meta = getattr(node, "meta", {}) or {}
    raw_values = meta.get("parent_ids")
    if raw_values is None and graph is not None:
        raw_values = graph.parents(node.node_id, "derived_from")
    out: list[int] = []
    for raw in raw_values or []:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value not in out:
            out.append(value)
    return out


def shares_any(left, right) -> bool:
    """Return whether two id collections intersect."""
    return bool(set(left or ()) & set(right or ()))


def find_duplicate(summary: str, assets, parents, existing, parents_of=None) -> object | None:
    """Return the in-flight intent duplicating a new direction.

    Args:
        summary: New intent summary.
        assets: New intent asset ids.
        parents: New intent upstream ids.
        existing: Candidate intent nodes.
        parents_of: Optional ``{node_id: [parent_id]}`` for existing nodes.

    Returns:
        The matching in-flight node, or ``None``.
    """
    fingerprint = direction_fingerprint(summary)
    if not fingerprint:
        return None
    parents_of = parents_of or {}
    for node in existing or ():
        if not in_flight(node):
            continue
        if direction_fingerprint(str(getattr(node, "text", ""))) != fingerprint:
            continue
        other_assets = intent_assets(node)
        other_parents = parents_of.get(node.node_id)
        if other_parents is None:
            other_parents = intent_parents(node)
        if shares_any(assets, other_assets):
            return node
        if shares_any(parents, other_parents):
            return node
        if not list(assets or ()) and not other_assets:
            return node
    return None

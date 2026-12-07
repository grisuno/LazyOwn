"""Cold-graph primitives: hot set, structural cold, signatures and grouping.

The compactor owns persistence and the LLM body cache; the set algebra is pure
so a revival, a signature change, or a re-grouping can be tested without a graph
on disk. A folded member is never left visible: ``covered_members`` is the
authority for hiding it from the overview.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable


def is_live_intent(node: object) -> bool:
    """Return whether a node keeps its chain hot."""
    return getattr(node, "kind", "") == "intent" and getattr(node, "state", "") in ("open", "running", "paused")


def is_foldable(node: object) -> bool:
    """Return whether a node may fold; digests never fold."""
    meta = getattr(node, "meta", {}) or {}
    if meta.get("cold_digest"):
        return False
    return getattr(node, "kind", "") in ("intent", "fact")


def is_digest(node: object) -> bool:
    """Return whether a node is a cold digest."""
    return bool((getattr(node, "meta", {}) or {}).get("cold_digest"))


def hot_set(
    nodes: Iterable[object],
    edges: Iterable[object],
    live: Callable[[object], bool] = is_live_intent,
) -> set[int]:
    """Compute hot nodes by reverse reachability from live intents.

    Args:
        nodes: Graph nodes with ``node_id``.
        edges: Graph edges with ``src`` and ``dst``.
        live: Predicate selecting live intents.

    Returns:
        Ids of live intents, their ancestors, and their direct children.
    """
    by_id = {int(getattr(node, "node_id", 0)): node for node in nodes}
    children: dict[int, list[int]] = {}
    parents: dict[int, list[int]] = {}
    for edge in edges:
        src, dst = int(getattr(edge, "src", 0)), int(getattr(edge, "dst", 0))
        if src not in by_id or dst not in by_id:
            continue
        children.setdefault(src, []).append(dst)
        parents.setdefault(dst, []).append(src)
    hot: set[int] = set()
    stack = [node_id for node_id, node in by_id.items() if live(node)]
    while stack:
        current = stack.pop()
        if current in hot:
            continue
        hot.add(current)
        stack.extend(parents.get(current, []))
    for node_id, node in by_id.items():
        if live(node):
            hot.update(children.get(node_id, []))
    return hot


def structural_cold(nodes: Iterable[object], hot: set[int], foldable: Callable[[object], bool] = is_foldable) -> set[int]:
    """Return foldable non-hot nodes before debounce."""
    return {
        int(getattr(node, "node_id", 0))
        for node in nodes
        if foldable(node) and int(getattr(node, "node_id", 0)) not in hot
    }


def content_versions(nodes: Iterable[object]) -> dict[int, int]:
    """Derive a content version per node from its text hash."""
    versions: dict[int, int] = {}
    for node in nodes:
        digest = hashlib.sha256(str(getattr(node, "text", "")).encode()).hexdigest()
        versions[int(getattr(node, "node_id", 0))] = int(digest[:8], 16)
    return versions


def block_signature(members: Iterable[int], anchors: Iterable[int], versions: dict[int, int]) -> str:
    """Hash sorted member and anchor ids with their content versions."""
    hasher = hashlib.sha256()
    for member in sorted(int(item) for item in members):
        hasher.update(f"m:{member}:{versions.get(member, 0)};".encode())
    for anchor in sorted(int(item) for item in anchors):
        hasher.update(f"a:{anchor}:{versions.get(anchor, 0)};".encode())
    return hasher.hexdigest()


def covered_members(nodes: Iterable[object]) -> set[int]:
    """Return ids already folded under active digests."""
    covered: set[int] = set()
    for node in nodes:
        meta = getattr(node, "meta", {}) or {}
        if not meta.get("cold_digest"):
            continue
        for member in meta.get("members", []) or []:
            try:
                covered.add(int(member))
            except (TypeError, ValueError):
                continue
    return covered


def group(
    eligible: set[int],
    edges: Iterable[object],
    nodes: dict[int, object],
    min_members: int,
) -> list[dict]:
    """Partition eligible nodes into foldable blocks.

    Connected components are folded; a singleton joins its siblings under the
    same non-digest parent so one parent never leaves one member visible.

    Args:
        eligible: Foldable node ids.
        edges: Graph edges.
        nodes: Node lookup by id.
        min_members: Minimum block size.

    Returns:
        Blocks ``{"members": [...], "anchors": [...]}`` sorted by first member.
    """
    children: dict[int, list[int]] = {}
    parents: dict[int, list[int]] = {}
    for edge in edges:
        src, dst = int(getattr(edge, "src", 0)), int(getattr(edge, "dst", 0))
        if src in eligible and dst in eligible:
            children.setdefault(src, []).append(dst)
            parents.setdefault(dst, []).append(src)
        elif dst in eligible:
            parents.setdefault(dst, []).append(src)
    parent_of: dict[int, int] = {node_id: node_id for node_id in eligible}

    def _find(value: int) -> int:
        while parent_of[value] != value:
            parent_of[value] = parent_of[parent_of[value]]
            value = parent_of[value]
        return value

    def _union(left: int, right: int) -> None:
        root_left, root_right = _find(left), _find(right)
        if root_left != root_right:
            parent_of[root_left] = root_right

    for src in eligible:
        for dst in children.get(src, []):
            _union(src, dst)
    comps: dict[int, list[int]] = {}
    for node_id in eligible:
        comps.setdefault(_find(node_id), []).append(node_id)
    singletons = [ids[0] for ids in comps.values() if len(ids) == 1]
    by_parent: dict[int, list[int]] = {}
    for single in singletons:
        for parent in parents.get(single, []):
            parent_node = nodes.get(parent)
            if parent_node is None or is_digest(parent_node):
                continue
            by_parent.setdefault(parent, []).append(single)
    for siblings in by_parent.values():
        if len(siblings) < 2:
            continue
        for idx in range(1, len(siblings)):
            _union(siblings[0], siblings[idx])
    regrouped: dict[int, list[int]] = {}
    for node_id in eligible:
        regrouped.setdefault(_find(node_id), []).append(node_id)
    blocks: list[dict] = []
    for ids in regrouped.values():
        if len(ids) < max(1, int(min_members)):
            continue
        ids.sort()
        member_set = set(ids)
        anchors = sorted(
            {
                parent
                for member in ids
                for parent in parents.get(member, [])
                if parent not in member_set
                and (nodes.get(parent) is None or not is_digest(nodes.get(parent)))
            }
        )
        blocks.append({"members": ids, "anchors": anchors})
    blocks.sort(key=lambda block: block["members"][0])
    return blocks

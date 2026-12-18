"""Group findings by deterministic fingerprint for operator projections."""

from __future__ import annotations

from collections import Counter
from typing import Any

from modules.loop.finding_fingerprint import node_fingerprint


def group_findings(findings: list[Any]) -> dict[str, Any]:
    """Group finding nodes by fingerprint (or stable node fallback).

    Args:
        findings: Exploration finding nodes.

    Returns:
        Mapping with ``groups`` (list), ``count`` and ``ungrouped``.
    """
    buckets: dict[str, list[Any]] = {}
    for node in findings or []:
        fp = node_fingerprint(node)
        key = fp or f"node:{int(getattr(node, 'node_id', 0) or 0)}"
        buckets.setdefault(key, []).append(node)
    groups: list[dict[str, Any]] = []
    ungrouped = 0
    for key, nodes in sorted(buckets.items()):
        if not key.startswith("fp:"):
            ungrouped += len(nodes)
        meta_rows = [getattr(node, "meta", {}) or {} for node in nodes]
        severities = Counter(str(meta.get("severity", "") or "unrated") for meta in meta_rows)
        statuses = Counter(str(meta.get("status", "") or "unidentified") for meta in meta_rows)
        groups.append(
            {
                "fingerprint": key if key.startswith("fp:") else "",
                "count": len(nodes),
                "node_ids": [int(getattr(node, "node_id", 0) or 0) for node in nodes],
                "severities": dict(sorted(severities.items())),
                "statuses": dict(sorted(statuses.items())),
                "title": str(getattr(nodes[0], "text", "") or "")[:200],
                "vulnclass": str(meta_rows[0].get("vulnclass", "") or ""),
            }
        )
    return {"groups": groups, "count": len(groups), "ungrouped": ungrouped}


def render(groups_payload: dict[str, Any], limit: int = 20) -> str:
    """Render grouped findings as compact lines."""
    lines: list[str] = []
    for group in (groups_payload.get("groups", []) or [])[: max(1, int(limit or 20))]:
        fp = group.get("fingerprint") or "(unfingerprinted)"
        lines.append(
            f"{fp} x{group.get('count', 0)} [{group.get('vulnclass', '')}] {str(group.get('title', ''))[:120]}"
        )
    return "\n".join(lines)


__all__ = ["group_findings", "render"]

"""Coverage frontier: the highest-value untested surface for the planner.

The coverage ledger records what was examined; this frontier projects what was
not. In coverage mode the planner receives a compact ranked list so it can pick
the next direction instead of rediscovering the gap, and the wrap-up lists the
remaining gaps. Ranking is deterministic and bounded.
"""

from __future__ import annotations

DEFAULT_TOP_N = 10
MAX_TOP_N = 50
_KIND_WEIGHT = {
    "service": 4,
    "app": 4,
    "endpoint": 3,
    "subdomain": 2,
    "ip": 2,
    "root_domain": 1,
}


def enabled(task_id: str, store) -> bool:
    """Return whether coverage mode is on for one task."""
    try:
        return bool((store.get(task_id) or {}).get("coverage_mode"))
    except Exception:
        return False


def _scope(store, task_id: str) -> list[dict]:
    """Return the task's authorized scope rows."""
    try:
        return list((store.get(task_id) or {}).get("scope", []) or [])
    except Exception:
        return []


def rows(task_id: str, graph, assets, store, top_n: int = DEFAULT_TOP_N) -> list[dict]:
    """Return ranked untested scoped assets.

    Args:
        task_id: Task identifier.
        graph: Exploration graph.
        assets: Asset graph.
        store: Task store.
        top_n: Maximum rows.

    Returns:
        Rows with ``asset_id``, ``kind``, ``value``, ``score`` and ``reason``.
    """
    limit = max(1, min(MAX_TOP_N, int(top_n or DEFAULT_TOP_N)))
    scope = _scope(store, task_id)
    try:
        untested = assets.untested_for(graph, scope, limit=limit * 4)
    except Exception:
        untested = []
    covered = set()
    try:
        from modules.loop import coverage_ledger

        covered = {str(row.get("surface", "")).lower() for row in coverage_ledger.entries(task_id)}
    except Exception:
        covered = set()
    out: list[dict] = []
    for asset in untested:
        value = str(getattr(asset, "value", ""))
        kind = str(getattr(asset, "kind", ""))
        score = _KIND_WEIGHT.get(kind, 1)
        reason = "untested asset"
        if value.lower() in covered:
            score += 1
            reason = "coverage record exists but the asset is not marked tested"
        linked = 0
        try:
            linked = len(graph.anchored_nodes(int(asset.asset_id)))
        except Exception:
            linked = 0
        if linked:
            score += min(3, linked)
            reason += f"; {linked} linked exploration node(s)"
        out.append(
            {
                "asset_id": int(getattr(asset, "asset_id", 0)),
                "kind": kind,
                "value": value[:200],
                "score": score,
                "reason": reason,
            }
        )
    out.sort(key=lambda row: (-row["score"], row["asset_id"]))
    return out[:limit]


def open_count(task_id: str, graph, assets, store) -> int:
    """Return how many scoped assets remain untested."""
    try:
        return len(assets.untested_for(graph, _scope(store, task_id), limit=10_000))
    except Exception:
        return 0


def render(task_id: str, graph, assets, store, top_n: int = DEFAULT_TOP_N, wrapup: bool = False) -> str:
    """Render the frontier as a bounded planner prompt block.

    Args:
        task_id: Task identifier.
        graph: Exploration graph.
        assets: Asset graph.
        store: Task store.
        top_n: Maximum rows.
        wrapup: Label the block as the remaining coverage at wrap-up.

    Returns:
        Prompt text, or an empty string when coverage mode is off or the
        frontier is empty.
    """
    if not enabled(task_id, store):
        return ""
    ranked = rows(task_id, graph, assets, store, top_n)
    total = open_count(task_id, graph, assets, store)
    if not ranked and not total:
        return "\n\n[Coverage frontier] every scoped asset is tested"
    label = "remaining at wrap-up" if wrapup else "next"
    lines = [f"\n\n[Coverage frontier: {total} untested scoped asset(s); {label} {len(ranked)}]"]
    lines.extend(
        f"- #{row['asset_id']} {row['kind']}:{row['value']} (score {row['score']}; {row['reason']})" for row in ranked
    )
    return "\n".join(lines)


def as_json(rows_list: list[dict], total: int = 0) -> str:
    """Serialise frontier rows for a model-facing tool result."""
    import json

    return json.dumps({"total": total, "rows": rows_list}, default=str)[:3000]

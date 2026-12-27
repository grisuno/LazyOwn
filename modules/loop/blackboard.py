"""Live read-only inheritance view across parent/child loop tasks.

A task may declare ``source_task_ids``. Instead of freezing a copy at spawn
time, this module walks the source chain on every read and returns the live
scope, facts, findings and goals owned by ancestor tasks. Child tasks can
never write through this view: it only reads source stores.
"""

from __future__ import annotations

from typing import Any

DEFAULT_LIMIT = 100
MAX_LIMIT = 500


def _store(store=None):
    """Return a TaskStore instance when none was injected."""
    if store is not None:
        return store
    from modules.lazy_loop import TaskStore

    return TaskStore()


def source_ids(task_id: str, store=None) -> list[str]:
    """Return recursive source task ids for one task, cycle-safe.

    Args:
        task_id: Child task identifier.
        store: Optional TaskStore-like object.

    Returns:
        Ordered source ids (closest parents first), excluding ``task_id``.
    """
    store = _store(store)
    ordered: list[str] = []
    seen: set[str] = {str(task_id or "")}
    queue = [str(task_id or "")]
    while queue:
        current = queue.pop(0)
        record = store.get(current) or {}
        for item in record.get("source_task_ids", []) or []:
            source = str(item or "").strip()
            if not source or source in seen:
                continue
            seen.add(source)
            ordered.append(source)
            queue.append(source)
    return ordered


def _row(source_id: str, node) -> dict[str, Any]:
    """Build one compact inherited graph row with provenance."""
    meta = dict(getattr(node, "meta", {}) or {})
    return {
        "source_task": source_id,
        "node_id": int(getattr(node, "node_id", 0)),
        "kind": str(getattr(node, "kind", "")),
        "state": str(getattr(node, "state", "")),
        "text": str(getattr(node, "text", ""))[:500],
        "label": f"{source_id}#{int(getattr(node, 'node_id', 0))}",
        "meta": {
            key: meta[key]
            for key in ("severity", "status", "vulnclass", "confidence", "cve", "technique_id")
            if meta.get(key) not in (None, "")
        },
    }


def _graph(task_id: str):
    """Open one exploration graph through the host seam."""
    from modules.lazy_loop import ExplorationGraph

    return ExplorationGraph(task_id)


def _nodes(source: str, kind: str, limit: int) -> list[dict[str, Any]]:
    """Read up to ``limit`` live nodes of one kind from a source task."""
    try:
        graph = _graph(source)
        rows = [_row(source, node) for node in graph.list(kind)]
    except Exception:
        return []
    rows.sort(key=lambda row: row["node_id"], reverse=True)
    return rows[:limit]


def facts(task_id: str, store=None, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
    """Return live facts from all ancestor tasks (newest per source first)."""
    cap = max(1, min(MAX_LIMIT, int(limit or DEFAULT_LIMIT)))
    out: list[dict[str, Any]] = []
    for source in source_ids(task_id, store):
        out.extend(_nodes(source, "fact", cap))
    return out[:cap]


def findings(task_id: str, store=None, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
    """Return live findings from all ancestor tasks."""
    cap = max(1, min(MAX_LIMIT, int(limit or DEFAULT_LIMIT)))
    out: list[dict[str, Any]] = []
    for source in source_ids(task_id, store):
        out.extend(_nodes(source, "finding", cap))
    return out[:cap]


def goals(task_id: str, store=None, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
    """Return live goals from all ancestor tasks."""
    cap = max(1, min(MAX_LIMIT, int(limit or DEFAULT_LIMIT)))
    out: list[dict[str, Any]] = []
    for source in source_ids(task_id, store):
        out.extend(_nodes(source, "goal", cap))
    return out[:cap]


def scope(task_id: str, store=None, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
    """Return live authorized scope entries from ancestor tasks."""
    store = _store(store)
    cap = max(1, min(MAX_LIMIT, int(limit or DEFAULT_LIMIT)))
    out: list[dict[str, Any]] = []
    for source in source_ids(task_id, store):
        record = store.get(source) or {}
        for item in record.get("scope", []) or []:
            out.append(
                {
                    "source_task": source,
                    "kind": str(item.get("kind", "")),
                    "value": str(item.get("value", "")),
                    "reason": str(item.get("reason", "")),
                }
            )
            if len(out) >= cap:
                return out
    return out


def view(task_id: str, store=None, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
    """Return the complete live inherited blackboard view, read-only."""
    store = _store(store)
    sources = source_ids(task_id, store)
    record = store.get(task_id) or {}
    return {
        "task_id": str(task_id or ""),
        "read_only": True,
        "sources": list(record.get("source_task_ids", []) or []) or sources,
        "ancestors": sources,
        "facts": facts(task_id, store, limit),
        "findings": findings(task_id, store, limit),
        "goals": goals(task_id, store, limit),
        "scope": scope(task_id, store, limit),
    }


def render(task_id: str, store=None, limit: int = 6, chars: int = 1200) -> str:
    """Render a bounded inherited blackboard block for agent prompts."""
    try:
        data = view(task_id, store, max(limit * 2, 12))
    except Exception:
        return ""
    if not data["ancestors"]:
        return ""
    lines = [
        f"Inherited blackboard (LIVE READ-ONLY; sources: {', '.join(data['ancestors'])}). "
        "Read from parent tasks; never mutate those sources."
    ]
    for row in data["findings"][:limit]:
        lines.append(
            f"- inherited finding [{row['source_task']}#{row['node_id']}] "
            f"{row['meta'].get('severity', '')} {row['text'][:120]}"
        )
    for row in data["facts"][:limit]:
        lines.append(f"- inherited fact [{row['source_task']}#{row['node_id']}] {row['text'][:120]}")
    for row in data["scope"][: max(2, limit // 2)]:
        lines.append(f"- inherited scope [{row['source_task']}] {row['kind']}:{row['value']}")
    return "\n".join(lines)[: max(200, int(chars or 1200))]


def set_sources(task_id: str, source_task_ids: list[str], store=None) -> dict[str, Any]:
    """Persist the source task chain on a child task record."""
    store = _store(store)
    clean: list[str] = []
    for item in source_task_ids or []:
        source = str(item or "").strip()
        if source and source != str(task_id) and source not in clean and store.get(source) is not None:
            clean.append(source)
    store.set_fields(task_id, {"source_task_ids": clean})
    return {"task_id": str(task_id or ""), "source_task_ids": clean}


__all__ = [
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "facts",
    "findings",
    "goals",
    "render",
    "scope",
    "set_sources",
    "source_ids",
    "view",
]

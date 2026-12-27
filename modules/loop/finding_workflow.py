"""Cross-task finding workflow for the operator console.

Reads findings from every task graph into one filterable catalogue and owns
the human actions around them: grouping, stats, asset tree, export,
lineage, follow-up ("deepen") intents, retest records, patch and delete.

The module is read-mostly and delegates graph mutations to the shared
``ExplorationGraph``/``LazyLoopEngine`` so lineage, leases and evidence GC
stay consistent with the autonomous loop.
"""

from __future__ import annotations

import io
import json
import time
import zipfile
from typing import Any

from modules.loop.vocabulary import SEV_RANK

MAX_FOLLOW_UP = 4000
MAX_RETEST_NOTES = 4000
MAX_EXPORT_ROWS = 5000
_RETEST_VERDICTS = ("reproduced", "fixed", "inconclusive", "skipped", "pending")
_PATCHABLE = ("status", "severity", "vulnclass", "name", "summary", "poc", "report", "level", "vstate", "severity_verified")


def _now() -> float:
    """Return current epoch seconds."""
    return time.time()


def _store_path(name: str):
    """Resolve one loop store file at call time."""
    from modules.loop.paths import store_path

    return store_path(name)


def _load_json(path, default):
    """Load one JSON mapping or return a copy of default."""
    from modules.loop.paths import load_json

    return load_json(path, default)


def _save_json(path, payload) -> None:
    """Persist one JSON mapping atomically."""
    from modules.loop.paths import save_json

    save_json(path, payload)


def _task_store():
    """Return a fresh task store."""
    from modules.lazy_loop import TaskStore

    return TaskStore()


def _graph(task_id: str):
    """Return a fresh exploration graph for a task."""
    from modules.lazy_loop import ExplorationGraph

    return ExplorationGraph(task_id)


def _activity(task_id: str):
    """Return a fresh activity log for a task."""
    from modules.lazy_loop import ActivityLog

    return ActivityLog(task_id)


def _engine():
    """Return a fresh loop engine."""
    from modules.lazy_loop import LazyLoopEngine

    return LazyLoopEngine()


def _finding_row(task_id: str, node, record: dict | None = None) -> dict:
    """Serialize one graph finding node into the operator catalogue row."""
    meta = dict(getattr(node, "meta", {}) or {})
    graph = None
    try:
        graph = _graph(task_id)
        asset_ids = graph.anchors_for(node.node_id)
    except Exception:
        asset_ids = []
    try:
        from modules.loop import report_bundles

        freshness = report_bundles.stale_report(meta)
    except Exception:
        freshness = {"stale": False, "warning": ""}
    record = record or {}
    return {
        "id": int(node.node_id),
        "node_id": int(node.node_id),
        "task_id": task_id,
        "task_name": str(record.get("name", "") or ""),
        "task_status": str(record.get("status", "") or ""),
        "task_description": str(record.get("description", "") or ""),
        "name": str(meta.get("name", "") or ""),
        "text": str(node.text or ""),
        "summary": str(meta.get("summary", "") or ""),
        "poc": str(meta.get("poc", "") or ""),
        "severity": str(meta.get("severity", "") or ""),
        "vulnclass": str(meta.get("vulnclass", "") or ""),
        "technique_id": str(meta.get("technique_id", "") or ""),
        "status": str(meta.get("status", "") or ""),
        "state": str(node.state or ""),
        "vstate": str(meta.get("vstate", "") or ""),
        "level": str(meta.get("level", "") or ""),
        "fingerprint": str(meta.get("fingerprint", "") or ""),
        "finding_ref": str(meta.get("finding_ref", "") or ""),
        "verified": bool(meta.get("severity_verified", False)),
        "poe_level": int(meta.get("poe_level", 0) or 0),
        "evidence_version": int(meta.get("evidence_version", 0) or 0),
        "report_chars": len(str(meta.get("report", "") or "")),
        "report_stale": bool(freshness.get("stale", False)),
        "stale_warning": str(freshness.get("warning", "") or ""),
        "asset_ids": [int(a) for a in asset_ids],
        "created": float(getattr(node, "created", 0.0) or 0.0),
        "updated": float(getattr(node, "updated", 0.0) or 0.0),
        "last_found_at": float(getattr(node, "updated", 0.0) or getattr(node, "created", 0.0) or 0.0),
        "meta": meta,
    }


def _all_rows() -> list[dict]:
    """Return every finding across every task."""
    rows: list[dict] = []
    store = _task_store()
    for record in store.list():
        task_id = str(record.get("task_id", "") or "")
        if not task_id:
            continue
        try:
            graph = _graph(task_id)
        except Exception:
            continue
        for node in graph.list("finding"):
            rows.append(_finding_row(task_id, node, record))
    return rows


def _matches(row: dict, filters: dict) -> bool:
    """Return whether one finding row matches the shared filter set."""
    task_id = str(filters.get("task_id", "") or filters.get("task", "") or "").strip()
    if task_id and row["task_id"] != task_id:
        return False
    severity = str(filters.get("severity", "") or "").strip().lower()
    if severity and row["severity"].lower() != severity:
        return False
    status = str(filters.get("status", "") or "").strip().lower()
    if status and row["status"].lower() != status:
        return False
    vulnclass = str(filters.get("vulnclass", "") or "").strip().lower()
    if vulnclass and row["vulnclass"].lower() != vulnclass:
        return False
    query = str(filters.get("q", "") or "").strip().lower()
    if query:
        haystack = " ".join(
            str(row.get(key, "") or "")
            for key in ("name", "text", "summary", "poc", "vulnclass", "technique_id", "task_id", "task_name")
        ).lower()
        if query not in haystack:
            return False
    asset_scope = str(filters.get("asset_scope", "") or "").strip().lower()
    if asset_scope:
        from modules.lazy_loop import AssetGraph

        try:
            assets = AssetGraph()
            ids = {row["task_id"] + ":" + str(a) for a in row.get("asset_ids", [])}
            if not ids:
                return False
            matched = False
            for key in ids:
                asset_id = int(key.split(":", 1)[1])
                asset = assets.get(asset_id)
                if asset is not None and asset_scope in str(asset.value).lower():
                    matched = True
                    break
            if not matched:
                return False
        except Exception:
            return False
    return True


def _sorted(rows: list[dict], sort: str = "") -> list[dict]:
    """Sort catalogue rows newest-first or by severity rank."""
    key = str(sort or "").strip().lower()
    if key == "severity":
        return sorted(rows, key=lambda r: (SEV_RANK.get(r.get("severity", ""), 5), -float(r.get("last_found_at", 0.0))))
    if key == "oldest":
        return sorted(rows, key=lambda r: float(r.get("created", 0.0)))
    return sorted(rows, key=lambda r: -float(r.get("last_found_at", 0.0) or r.get("created", 0.0)))


def filter_rows(filters: dict | None = None, *, limit: int = 200, offset: int = 0, sort: str = "") -> list[dict]:
    """Return filtered finding rows (shared by list/group/export/asset tree)."""
    filters = filters or {}
    rows = [row for row in _all_rows() if _matches(row, filters)]
    rows = _sorted(rows, sort or str(filters.get("sort", "") or ""))
    return rows[max(0, int(offset or 0)) : max(0, int(offset or 0)) + max(1, int(limit or 200))]


def count_rows(filters: dict | None = None) -> int:
    """Return the total number of findings matching a filter set."""
    return len(filter_rows(filters, limit=MAX_EXPORT_ROWS, offset=0))


def list_findings(
    filters: dict | None = None, page: int = 1, limit: int = 50, sort: str = ""
) -> dict:
    """Return one paginated finding catalogue page."""
    page = max(1, int(page or 1))
    limit = max(1, min(200, int(limit or 50)))
    filters = dict(filters or {})
    rows = _sorted([row for row in _all_rows() if _matches(row, filters)], sort or str(filters.get("sort", "") or ""))
    start = (page - 1) * limit
    return {
        "items": rows[start : start + limit],
        "total": len(rows),
        "page": page,
        "page_size": limit,
    }


def resolve_finding(identifier: Any, task_id: str = "") -> tuple[str, int]:
    """Resolve a finding from ``task:node``, a task-scoped id or a global id.

    Returns:
        ``(task_id, node_id)``.

    Raises:
        KeyError: When no task graph holds that finding.
    """
    text = str(identifier or "").strip()
    if ":" in text:
        left, right = text.split(":", 1)
        task_id, text = left.strip(), right.strip()
    if task_id and text.isdigit():
        graph = _graph(task_id)
        node = graph.get(int(text))
        if node is None or node.kind != "finding":
            raise KeyError(f"finding not found: {identifier}")
        return task_id, int(text)
    if not text.isdigit():
        raise KeyError(f"finding not found: {identifier}")
    node_id = int(text)
    for record in _task_store().list():
        candidate = str(record.get("task_id", "") or "")
        if not candidate:
            continue
        try:
            node = _graph(candidate).get(node_id)
        except Exception:
            continue
        if node is not None and node.kind == "finding":
            return candidate, node_id
    raise KeyError(f"finding not found: {identifier}")


def get_finding(identifier: Any, task_id: str = "") -> dict:
    """Return one finding row resolved by global or task-scoped identifier."""
    resolved_task, node_id = resolve_finding(identifier, task_id)
    store = _task_store()
    node = _graph(resolved_task).get(node_id)
    if node is None or node.kind != "finding":
        raise KeyError(f"finding not found: {identifier}")
    row = _finding_row(resolved_task, node, store.get(resolved_task) or {})
    row["retests"] = list_retests(resolved_task, node_id)
    row["lineage"] = lineage(resolved_task, node_id)
    return row


def patch_finding(identifier: Any, values: dict, task_id: str = "", actor: str = "human") -> dict:
    """Patch operator-editable fields on one finding node."""
    if not isinstance(values, dict) or not values:
        raise ValueError("patch body is required")
    resolved_task, node_id = resolve_finding(identifier, task_id)
    graph = _graph(resolved_task)
    node = graph.get(node_id)
    if node is None or node.kind != "finding":
        raise KeyError(f"finding not found: {identifier}")
    changed: dict[str, Any] = {}
    meta = node.meta
    for key in ("status", "severity", "vulnclass", "name", "summary", "poc", "report", "level", "vstate"):
        if key in values:
            value = str(values.get(key) or "")[: (4000 if key in ("report", "poc", "summary") else 200)]
            if key == "severity":
                value = value.lower()
                if value and value not in ("critical", "high", "medium", "low", "info", ""):
                    raise ValueError("severity must be critical|high|medium|low|info")
            meta[key] = value
            changed[key] = value
    if "text" in values and str(values.get("text") or "").strip():
        node.text = str(values.get("text")).strip()[:600]
        changed["text"] = node.text
    if not changed:
        raise ValueError("no editable fields supplied")
    meta["evidence_version"] = int(meta.get("evidence_version", 0) or 0) + 1
    meta["edited_by"] = actor
    node.updated = _now()
    graph.persist()
    _activity(resolved_task).emit("human", "finding-edit", f"finding #{node_id} patched: {','.join(sorted(changed))}")
    return _finding_row(resolved_task, node, _task_store().get(resolved_task) or {})


def delete_finding(identifier: Any, task_id: str = "", actor: str = "human") -> bool:
    """Delete one finding node and its incident lineage edges."""
    resolved_task, node_id = resolve_finding(identifier, task_id)
    graph = _graph(resolved_task)
    node = graph.get(node_id)
    if node is None or node.kind != "finding":
        raise KeyError(f"finding not found: {identifier}")
    graph.remove_nodes([node_id])
    try:
        from modules.evidence_store import EvidenceStore

        valid = {n.node_id for n in graph.list("finding")}
        EvidenceStore(resolved_task).gc(valid)
    except Exception:
        pass
    _activity(resolved_task).emit("human", "finding-delete", f"finding #{node_id} deleted by {actor}")
    return True


def groups(filters: dict | None = None, page: int = 1, limit: int = 10, sort: str = "") -> dict:
    """Return findings grouped by origin task (the global 'by task' view)."""
    page = max(1, int(page or 1))
    limit = max(1, min(100, int(limit or 10)))
    filters = dict(filters or {})
    rows = [row for row in _all_rows() if _matches(row, filters)]
    buckets: dict[str, list[dict]] = {}
    for row in rows:
        buckets.setdefault(row["task_id"], []).append(row)
    groups_out = []
    for task_id, items in buckets.items():
        counts = {"critical": 0, "high": 0, "medium": 0, "low": 0}
        for item in items:
            sev = str(item.get("severity", "")).lower()
            if sev in counts:
                counts[sev] += 1
        record = _task_store().get(task_id) or {}
        groups_out.append(
            {
                "task_id": task_id,
                "task_name": str(record.get("name", "") or ""),
                "task_description": str(record.get("description", "") or ""),
                "task_status": str(record.get("status", "") or ""),
                "count": len(items),
                **counts,
                "last_found_at": max(float(i.get("last_found_at", 0.0) or 0.0) for i in items),
            }
        )
    if str(sort or filters.get("sort", "")).lower() == "severity":
        groups_out.sort(
            key=lambda g: (
                g["critical"] * 4 + g["high"] * 3 + g["medium"] * 2 + g["low"],
                g["last_found_at"],
            ),
            reverse=True,
        )
    else:
        groups_out.sort(key=lambda g: (g["last_found_at"], g["task_id"]), reverse=True)
    total_groups = len(groups_out)
    start = (page - 1) * limit
    return {
        "items": groups_out[start : start + limit],
        "total": total_groups,
        "finding_total": len(rows),
        "page": page,
        "page_size": limit,
    }


def stats(filters: dict | None = None) -> dict:
    """Return finding aggregates by severity, status, vulnclass and task."""
    rows = filter_rows(filters, limit=MAX_EXPORT_ROWS)
    by_severity: dict[str, int] = {}
    by_status: dict[str, int] = {}
    by_vulnclass: dict[str, int] = {}
    by_task: dict[str, int] = {}
    for row in rows:
        by_severity[row["severity"] or "unrated"] = by_severity.get(row["severity"] or "unrated", 0) + 1
        by_status[row["status"] or "unknown"] = by_status.get(row["status"] or "unknown", 0) + 1
        by_vulnclass[row["vulnclass"] or "unknown"] = by_vulnclass.get(row["vulnclass"] or "unknown", 0) + 1
        by_task[row["task_id"]] = by_task.get(row["task_id"], 0) + 1
    return {
        "total": len(rows),
        "by_severity": dict(sorted(by_severity.items())),
        "by_status": dict(sorted(by_status.items())),
        "by_vulnclass": dict(sorted(by_vulnclass.items())),
        "by_task": dict(sorted(by_task.items())),
    }


def asset_tree(filters: dict | None = None) -> dict:
    """Build the 'by asset' tree: assets carrying matching findings."""
    from modules.lazy_loop import AssetGraph

    rows = filter_rows(filters, limit=MAX_EXPORT_ROWS)
    assets = AssetGraph()
    by_asset: dict[int, list[dict]] = {}
    for row in rows:
        for asset_id in row.get("asset_ids", []):
            by_asset.setdefault(int(asset_id), []).append(
                {"id": row["id"], "task_id": row["task_id"], "name": row["name"] or row["text"][:80], "severity": row["severity"]}
            )
    nodes = []
    for asset_id, findings in by_asset.items():
        asset = assets.get(asset_id)
        if asset is None:
            continue
        nodes.append(
            {
                "asset_id": asset_id,
                "kind": asset.kind,
                "value": asset.value,
                "parent_id": int(asset.parent_id or 0),
                "count": len(findings),
                "findings": findings,
            }
        )
    return {"nodes": sorted(nodes, key=lambda n: n["value"]), "total_assets": len(nodes), "total_findings": len(rows)}


def lineage(task_id: str, node_id: int) -> dict:
    """Return the ancestry subgraph of one finding node."""
    graph = _graph(task_id)
    root = graph.get(int(node_id))
    if root is None:
        raise KeyError(f"finding not found: {node_id}")
    seen: set[int] = {int(node_id)}
    queue = [int(node_id)]
    nodes = []
    edges = []
    while queue:
        current = queue.pop(0)
        node = graph.get(current)
        if node is None:
            continue
        nodes.append(
            {
                "id": node.node_id,
                "kind": node.kind,
                "text": str(node.text)[:300],
                "state": node.state,
                "meta": dict(node.meta or {}),
                "created": node.created,
                "updated": node.updated,
            }
        )
        for edge in graph.edges:
            if edge.dst == current and edge.src not in seen:
                parent = graph.get(edge.src)
                if parent is not None:
                    seen.add(edge.src)
                    queue.append(edge.src)
                    edges.append({"src": edge.src, "dst": edge.dst, "kind": edge.kind})
        for parent_id in graph.parents(current):
            if parent_id not in seen and graph.get(parent_id) is not None:
                seen.add(parent_id)
                queue.append(parent_id)
    return {
        "task_id": task_id,
        "finding_id": int(node_id),
        "root": _finding_row(task_id, root, _task_store().get(task_id) or {}),
        "nodes": nodes,
        "edges": edges,
    }


def deepen(identifier: Any, description: str, task_id: str = "") -> dict:
    """Create a high-priority follow-up intent under the finding's task."""
    clean = str(description or "").strip()
    if not clean:
        raise ValueError("description is required")
    if len(clean) > MAX_FOLLOW_UP:
        raise ValueError(f"description must be at most {MAX_FOLLOW_UP} characters")
    resolved_task, node_id = resolve_finding(identifier, task_id)
    graph = _graph(resolved_task)
    node = graph.get(node_id)
    if node is None or node.kind != "finding":
        raise KeyError(f"finding not found: {identifier}")
    asset_ids = graph.anchors_for(node_id)
    engine = _engine()
    intent = engine.add_intent(resolved_task, clean[:300], asset_ids=asset_ids, parent_ids=[node_id], priority=9)
    _activity(resolved_task).emit(
        "human",
        "finding-followup",
        f"finding #{node_id} follow-up intent #{intent.node_id}: {clean[:160]}",
        intent_id=intent.node_id,
    )
    return {
        "task_id": resolved_task,
        "finding_id": node_id,
        "intent_id": int(intent.node_id),
        "state": str(intent.state or "open"),
        "queued": str((_task_store().get(resolved_task) or {}).get("status", "")) == "queued",
    }


def _featured_markdown(rows: list[dict]) -> str:
    """Render selected findings as a Markdown report."""
    lines = ["# LazyOwn Findings Export", "", f"Exported: {time.strftime('%Y-%m-%d %H:%M:%S')}", ""]
    for row in rows:
        lines.append(f"## [{str(row.get('severity') or 'unrated').upper()}] {row.get('name') or row.get('text', '')[:120]}")
        lines.append("")
        lines.append(f"- Task: `{row.get('task_id')}` ({row.get('task_name') or 'unnamed'})")
        lines.append(f"- Finding: `{row.get('task_id')}:{row.get('node_id')}`")
        lines.append(f"- Status: {row.get('status') or 'unknown'} | Vulnclass: {row.get('vulnclass') or '-'}")
        lines.append(f"- Fingerprint: `{row.get('fingerprint') or '-'}`")
        if row.get("summary"):
            lines.extend(["", "### Summary", "", str(row["summary"])[:4000]])
        if row.get("poc"):
            lines.extend(["", "### PoC", "", "```", str(row["poc"])[:4000], "```"])
        if row.get("report"):
            lines.extend(["", "### Report", "", str(row["report"])[:8000]])
        lines.append("")
    return "\n".join(lines)


def export_findings(filters: dict | None = None, fmt: str = "md", selected: list[str] | None = None) -> dict:
    """Export filtered or selected findings as Markdown/JSON or a Markdown ZIP.

    Returns:
        Dict with ``body`` (bytes), ``filename`` and ``content_type``.
    """
    filters = dict(filters or {})
    all_rows = [row for row in _all_rows() if _matches(row, filters)]
    if selected:
        wanted = {str(item) for item in selected}
        rows = [row for row in all_rows if f"{row['task_id']}:{row['node_id']}" in wanted or str(row["node_id"]) in wanted]
    else:
        rows = _sorted(all_rows, str(filters.get("sort", "") or ""))[:MAX_EXPORT_ROWS]
    fmt = str(fmt or "md").strip().lower()
    stamp = time.strftime("%Y%m%d_%H%M%S")
    if fmt in ("json", "jsonl"):
        body = json.dumps(rows, ensure_ascii=False, indent=2).encode("utf-8")
        return {"body": body, "filename": f"findings_{stamp}.json", "content_type": "application/json"}
    if fmt == "md-zip":
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for row in rows:
                path = f"{row['task_id']}_{row['node_id']}.md"
                archive.writestr(path, _featured_markdown([row]))
            archive.writestr("index.md", _featured_markdown(rows))
        return {
            "body": buffer.getvalue(),
            "filename": f"findings_{stamp}.zip",
            "content_type": "application/zip",
        }
    return {
        "body": _featured_markdown(rows).encode("utf-8"),
        "filename": f"findings_{stamp}.md",
        "content_type": "text/markdown; charset=utf-8",
    }


class RetestStore:
    """Persisted finding retest records scoped to one task.

    Records are append-only in spirit: creation inserts ``pending`` and the
    terminal verdict update stamps the same row so the operator sees the
    full history including inconclusive/skipped runs.
    """

    def __init__(self, task_id: str) -> None:
        """Bind the per-task retest ledger."""
        self.task_id = str(task_id or "")
        self._path = _store_path(f"retests_{self.task_id}.json")
        self._raw = _load_json(self._path, {"seq": 0, "items": []})

    def _persist(self) -> None:
        """Persist the ledger."""
        _save_json(self._path, self._raw)

    def list(self, finding_id: int | None = None) -> list[dict]:
        """Return retest records newest-first, optionally for one finding."""
        rows = list(self._raw.get("items", []) or [])
        if finding_id is not None:
            rows = [r for r in rows if int(r.get("finding_id", 0) or 0) == int(finding_id)]
        return sorted(rows, key=lambda r: -float(r.get("created", 0.0) or 0.0))

    def active(self) -> list[dict]:
        """Return retest records still pending/running."""
        return [r for r in self.list() if str(r.get("status", "")) in ("pending", "running")]

    def create(self, finding_id: int, notes: str = "", mode: str = "inline") -> dict:
        """Create one retest record."""
        clean = str(notes or "").strip()
        if len(clean) > MAX_RETEST_NOTES:
            raise ValueError(f"notes must be at most {MAX_RETEST_NOTES} characters")
        self._raw = _load_json(self._path, {"seq": 0, "items": []})
        seq = int(self._raw.get("seq", 0) or 0) + 1
        self._raw["seq"] = seq
        record = {
            "id": seq,
            "task_id": self.task_id,
            "finding_id": int(finding_id),
            "notes": clean,
            "status": "pending",
            "verdict": "",
            "summary": "",
            "evidence": "",
            "attempts": 0,
            "mode": str(mode or "inline")[:40],
            "created": _now(),
            "updated": _now(),
            "finished": 0.0,
            "actor": "operator",
        }
        self._raw.setdefault("items", []).append(record)
        self._persist()
        return dict(record)

    def complete(
        self,
        retest_id: int,
        verdict: str,
        summary: str = "",
        evidence: str = "",
        attempts: int = 0,
        reason: str = "",
    ) -> dict:
        """Record the terminal verdict of one retest."""
        verdict = str(verdict or "").strip().lower()
        if verdict not in _RETEST_VERDICTS or verdict == "pending":
            verdict = "inconclusive"
        self._raw = _load_json(self._path, {"seq": 0, "items": []})
        updated: dict = {}
        for row in self._raw.get("items", []) or []:
            if int(row.get("id", 0) or 0) != int(retest_id):
                continue
            row["status"] = "done"
            row["verdict"] = verdict
            row["summary"] = str(summary or "")[:4000]
            row["evidence"] = str(evidence or "")[:8000]
            row["attempts"] = max(0, int(attempts or 0))
            row["stop_reason"] = str(reason or "")[:300]
            row["updated"] = _now()
            row["finished"] = _now()
            updated = dict(row)
            break
        if updated:
            self._persist()
        return updated

    def finish_without_verdict(self, retest_id: int, status: str = "failed", reason: str = "") -> dict:
        """Mark one retest failed/cancelled without inventing a verdict."""
        self._raw = _load_json(self._path, {"seq": 0, "items": []})
        updated: dict = {}
        for row in self._raw.get("items", []) or []:
            if int(row.get("id", 0) or 0) != int(retest_id):
                continue
            row["status"] = str(status or "failed")
            row["verdict"] = ""
            row["stop_reason"] = str(reason or "")[:300]
            row["updated"] = _now()
            row["finished"] = _now()
            updated = dict(row)
            break
        if updated:
            self._persist()
        return updated

    def cancel(self, retest_id: int, reason: str = "") -> dict:
        """Cancel one pending/running retest."""
        return self.finish_without_verdict(retest_id, "cancelled", reason or "cancelled by operator")


def list_retests(task_id: str, finding_id: int | None = None) -> list[dict]:
    """Return persisted retests for one task/finding."""
    return RetestStore(task_id).list(finding_id)


def list_active_retests() -> list[dict]:
    """Return pending/running retests across every task."""
    out: list[dict] = []
    for record in _task_store().list():
        task_id = str(record.get("task_id", "") or "")
        if task_id:
            out.extend(RetestStore(task_id).active())
    return out


def _gate(task_id: str):
    """Build the guard/scope gate used for C2-triggered retest replay."""

    def _gate(command: str) -> str:
        try:
            from modules.lazy_loop import Guard

            decision = Guard(task_id).check("retest", command, source="retest")
        except Exception as exc:
            return f"guard unavailable: {exc}"
        if str(decision.get("action", "")) != "allow":
            return f"guard {decision.get('action')}: {decision.get('reason', '')}"
        from core.command_scope import payload_scope_refusal

        return payload_scope_refusal(command)

    return _gate


def run_retest(task_id: str, finding_id: int, notes: str = "", executor=None) -> dict:
    """Execute the existing Retester and persist the resulting record."""
    from modules.lazy_loop import Retester, TrafficLog

    graph = _graph(task_id)
    node = graph.get(int(finding_id))
    if node is None or node.kind != "finding":
        raise KeyError(f"finding not found: {finding_id}")
    store = RetestStore(task_id)
    record = store.create(finding_id, notes)
    try:
        retester = Retester(graph, _activity(task_id), TrafficLog(task_id), gate=_gate(task_id))
        result = retester.retest(int(finding_id), executor=executor, note=notes)
        verdict = str((result or {}).get("verdict", "inconclusive"))
        refreshed = graph.get(int(finding_id))
        evidence = str(((refreshed.meta if refreshed else {}) or {}).get("retest", {}).get("evidence", ""))
        attempts = int(((refreshed.meta if refreshed else {}) or {}).get("retest", {}).get("attempts", 0) or 0)
        completed = store.complete(
            int(record["id"]),
            verdict,
            summary=f"retest verdict: {verdict}",
            evidence=evidence,
            attempts=attempts,
        )
        return {"retest": completed, "result": result, "created": True}
    except Exception as exc:
        store.finish_without_verdict(int(record["id"]), "failed", str(exc)[:300])
        raise


def start_retest(task_id: str, finding_id: int, notes: str = "", executor=None) -> dict:
    """Run a retest inline (compatibility wrapper for the async upstream API)."""
    return run_retest(task_id, finding_id, notes=notes, executor=executor)


__all__ = [
    "MAX_FOLLOW_UP",
    "MAX_RETEST_NOTES",
    "RetestStore",
    "asset_tree",
    "count_rows",
    "deepen",
    "delete_finding",
    "export_findings",
    "filter_rows",
    "get_finding",
    "groups",
    "lineage",
    "list_active_retests",
    "list_findings",
    "list_retests",
    "patch_finding",
    "resolve_finding",
    "run_retest",
    "start_retest",
    "stats",
]

"""Per-finding report bundles and stale-report detection.

A bundle freezes everything an operator or reviewer needs for one finding:
the finding metadata and report, traffic exchanges with raw-output checksums,
archived evidence bodies/blobs, reporter activity and report freshness. A
report whose recorded evidence version trails the finding's current evidence
version is flagged stale everywhere it is rendered.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

BUNDLE_VERSION = 1
MAX_RAW_OUTPUT_CHARS = 20000
MAX_ACTIVITY_ROWS = 200


def _now() -> float:
    """Return current epoch seconds."""
    from modules.loop.paths import now_epoch

    return now_epoch()


def _safe_id(value: Any) -> int:
    """Return a positive integer id or 0."""
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


def _version(meta: dict) -> int:
    """Return the finding's current evidence version."""
    try:
        return int(meta.get("evidence_version", 1) or 1)
    except (TypeError, ValueError):
        return 1


def _report_version(meta: dict) -> int:
    """Return the evidence version the current report was written against."""
    try:
        return int(meta.get("report_evidence_version", 0) or 0)
    except (TypeError, ValueError):
        return 0


def stale_report(meta: dict) -> dict[str, Any]:
    """Return freshness status for one finding report.

    Args:
        meta: Finding node metadata.

    Returns:
        Dict with ``stale``, ``warning``, ``report_evidence_version`` and
        ``evidence_version``.
    """
    data = dict(meta or {})
    report = str(data.get("report", "") or "").strip()
    current = _version(data)
    written = _report_version(data)
    stale = bool(report) and (written <= 0 or written < current)
    warning = ""
    if stale:
        warning = (
            f"report stale: evidence v{current} is newer than report v{written or 0}; "
            "regenerate or update the report before sharing it"
        )
    return {
        "stale": stale,
        "warning": warning,
        "report_evidence_version": written,
        "evidence_version": current,
    }


def stale_warning(meta: dict) -> str:
    """Return the stale-report warning text, empty when fresh."""
    return str(stale_report(meta).get("warning", "") or "")


def _canonical(value: Any) -> str:
    """Return stable JSON for hashing."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _traffic_section(task_id: str, finding_id: int, graph) -> list[dict[str, Any]]:
    """Collect linked traffic exchanges with output checksums."""
    from modules import wire_capture
    from modules.lazy_loop import TrafficLog

    traffic = TrafficLog(task_id)
    records: list[dict[str, Any]] = []
    try:
        refs = traffic.evidence(finding_id, graph)
    except Exception:
        refs = list(graph.get(finding_id).meta.get("traffic_refs", []) or []) if graph.get(finding_id) else []
    for ref in refs:
        digest = str((ref or {}).get("digest", "")) if isinstance(ref, dict) else str(ref or "")
        if not digest:
            continue
        record = traffic.get(digest) or {}
        raw = ""
        try:
            raw = str(traffic.wire(digest) or "")
        except Exception:
            raw = ""
        body = raw or str(record.get("output", "") or record.get("preview", ""))
        wire_sha = hashlib.sha256(body.encode("utf-8", errors="replace")).hexdigest() if body else ""
        rows = {
            "digest": digest,
            "role": str((ref or {}).get("role", "supporting")) if isinstance(ref, dict) else "supporting",
            "note": str((ref or {}).get("note", "")) if isinstance(ref, dict) else "",
            "command": str(record.get("command", ""))[:2000],
            "preview": str(record.get("preview", ""))[:2000],
            "bytes": int(record.get("bytes", 0) or 0),
            "truncated": bool(record.get("truncated", False)),
            "raw_sha256": wire_sha,
            "raw_chars": len(body),
            "raw_output": body[:MAX_RAW_OUTPUT_CHARS],
            "ts": float(record.get("ts", 0.0) or 0.0),
        }
        try:
            if wire_capture.WireStore(task_id).truncated(digest):
                rows["wire_truncated"] = True
        except Exception:
            pass
        records.append(rows)
    return records


def _evidence_section(task_id: str, finding_id: int) -> tuple[list[dict], list[dict]]:
    """Collect inline evidence items and blob metadata for a finding."""
    items: list[dict] = []
    blobs: list[dict] = []
    try:
        from modules.loop import evidence_store

        items = evidence_store.EvidenceStore(task_id).for_finding(finding_id)
    except Exception:
        items = []
    try:
        from modules.loop import evidence_blobs

        blobs = evidence_blobs.list_blobs(task_id, finding_id=finding_id, limit=200)
    except Exception:
        blobs = []
    return items, blobs


def _activity_section(task_id: str, finding_id: int, intent_id: int = 0) -> list[dict[str, Any]]:
    """Collect recent activity rows related to a finding or its intent."""
    try:
        from modules.lazy_loop import ActivityLog

        rows = ActivityLog(task_id).read(5000)
    except Exception:
        return []
    needle = f"finding #{finding_id}"
    selected = []
    for row in rows:
        text = str(row.get("text", "") or "")
        if needle in text.lower() or (intent_id and int(row.get("intent_id", 0) or 0) == int(intent_id)):
            selected.append(dict(row))
    return selected[-MAX_ACTIVITY_ROWS:]


def finding_bundle(task_id: str, finding_id: int, graph=None, store=None) -> dict[str, Any]:
    """Build the complete per-finding report bundle.

    Args:
        task_id: Task owning the finding.
        finding_id: Finding graph node id.
        graph: Optional ExplorationGraph override.
        store: Optional TaskStore override.

    Returns:
        Bundle mapping with ``bundle_sha256`` and ``stale_warning``.

    Raises:
        KeyError: The finding does not exist in the task.
    """
    from modules.lazy_loop import ExplorationGraph

    graph = graph or ExplorationGraph(task_id)
    node = graph.get(_safe_id(finding_id))
    if node is None or node.kind != "finding":
        raise KeyError(f"unknown finding: {finding_id}")
    meta = dict(node.meta or {})
    freshness = stale_report(meta)
    traffic_rows = _traffic_section(task_id, node.node_id, graph)
    evidence_items, evidence_blobs = _evidence_section(task_id, node.node_id)
    intent_id = 0
    for parent_id in graph.parents(node.node_id):
        parent = graph.get(parent_id)
        if parent is not None and parent.kind == "intent":
            intent_id = parent.node_id
            break
    assets = []
    try:
        from modules.lazy_loop import AssetGraph

        asset_graph = AssetGraph()
        for asset_id in graph.anchors_for(node.node_id):
            asset = asset_graph.get(asset_id)
            if asset is not None:
                assets.append({"asset_id": asset.asset_id, "kind": asset.kind, "value": asset.value})
    except Exception:
        assets = []
    bundle: dict[str, Any] = {
        "version": BUNDLE_VERSION,
        "task_id": str(task_id),
        "finding_id": node.node_id,
        "created": _now(),
        "finding": {
            "node_id": node.node_id,
            "text": node.text,
            "state": node.state,
            "meta": meta,
            "report": str(meta.get("report", "") or ""),
            "report_stale": freshness,
        },
        "report_stale": freshness,
        "stale_warning": freshness.get("warning", ""),
        "intent_id": intent_id,
        "assets": assets,
        "evidence": evidence_items,
        "blobs": evidence_blobs,
        "traffic": traffic_rows,
        "activity": _activity_section(task_id, node.node_id, intent_id),
    }
    digest = hashlib.sha256(_canonical(bundle).encode("utf-8")).hexdigest()
    bundle["bundle_sha256"] = digest
    return bundle


def export_bundle(task_id: str, finding_id: int, dest: str | Path | None = None) -> dict[str, Any]:
    """Write one finding bundle as a JSON file and return its manifest."""
    from modules.loop.paths import store_path

    bundle = finding_bundle(task_id, finding_id)
    target = Path(dest) if dest else store_path(f"finding_bundle_{task_id}_{int(finding_id)}.json")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = json.dumps(bundle, ensure_ascii=False, indent=2, default=str).encode("utf-8")
    target.write_bytes(data)
    try:
        target.chmod(0o600)
    except OSError:
        pass
    try:
        from modules.lazy_loop import ActivityLog

        ActivityLog(task_id).emit(
            "reporter",
            "bundle",
            f"finding #{finding_id} bundle exported ({len(data)} bytes, sha={bundle['bundle_sha256'][:12]})",
        )
    except Exception:
        pass
    return {
        "path": str(target),
        "bytes": len(data),
        "bundle_sha256": bundle["bundle_sha256"],
        "stale_warning": bundle.get("stale_warning", ""),
        "finding_id": int(finding_id),
        "task_id": str(task_id),
    }


def report_freshness_rows(graph) -> list[dict[str, Any]]:
    """Return stale status rows for every finding in a graph."""
    rows = []
    for node in graph.list("finding"):
        info = stale_report(node.meta or {})
        if info["stale"]:
            rows.append({"finding_id": node.node_id, "text": node.text[:200], **info})
    return rows


__all__ = [
    "BUNDLE_VERSION",
    "export_bundle",
    "finding_bundle",
    "report_freshness_rows",
    "stale_report",
    "stale_warning",
]

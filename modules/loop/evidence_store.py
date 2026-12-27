"""Durable evidence store extracted from ``modules.lazy_loop``.

``EvidenceStore`` snapshots bound exchanges next to the per-task traffic
ledger so a finding's proof survives ledger rotation. The persistence
shims resolve the leaf modules at call time, keeping the historical
``modules.loop.paths`` test seams. ``modules.lazy_loop`` re-exports the
class under its historical name.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


def _ctx():
    """Return the loop composition context for call-time lookups."""
    from modules.loop.context import LoopRuntime

    return LoopRuntime.context()


def _now() -> float:
    """Return current epoch seconds (leaf shim)."""
    from modules.loop.paths import now_epoch

    return now_epoch()


def _store_path(name: str):
    """Return JSON store path through the host seam.

    The host delegates to the leaf resolver at call time, so patching
    either ``modules.lazy_loop._store_path`` or
    ``modules.loop.paths.store_path`` keeps working.
    """
    from modules import lazy_loop as _host

    return _host._store_path(name)


def _load_json(path, default):
    """Load JSON mapping from path or return default copy (leaf shim)."""
    from modules.loop.paths import load_json

    return load_json(path, default)


def _save_json(path, payload) -> None:
    """Atomically persist payload to path (leaf shim)."""
    from modules.loop.paths import save_json

    save_json(path, payload)


def _read_jsonl(path, limit: int = 0):
    """Read JSON lines from path, newest order preserved, errors skipped."""
    from core.atomic_store import read_jsonl

    return read_jsonl(path, limit)


class EvidenceStore:
    """Durable PoC/evidence vault per task like evidence/store."""

    def __init__(self, task_id: str) -> None:
        """Bind vault to task."""
        self.task_id = task_id
        self._path = _store_path(f"evidence_{task_id}.json")

    def _load(self) -> dict:
        """Load vault payload."""
        return _load_json(self._path, {"seq": 0, "items": []})

    def add(self, finding_id: int, kind: str, body: str) -> dict:
        """Attach evidence to a finding and return the record.

        The ``sha256`` binds the full source output (provenance), the
        ``sha256_stored`` binds the retained inline copy so ``verify``
        can re-check the artefact on disk.
        """
        payload = self._load()
        payload["seq"] = int(payload.get("seq", 0)) + 1
        full = body or ""
        text = full[:4000]
        item = {
            "id": payload["seq"],
            "finding_id": int(finding_id),
            "kind": kind[:40] or "note",
            "body": text,
            "ts": _now(),
            "sha256": hashlib.sha256(full.encode()).hexdigest(),
            "sha256_stored": hashlib.sha256(text.encode()).hexdigest(),
        }
        try:
            from modules.loop import evidence_blobs

            if full:
                blob = evidence_blobs.put(
                    self.task_id,
                    full,
                    kind=kind[:40] or "note",
                    source="evidence_store",
                    finding_id=int(finding_id),
                )
                item["blob_sha256"] = blob.get("sha256", "")
                item["blob_bytes"] = int(blob.get("bytes", 0) or 0)
        except Exception:
            pass
        payload.setdefault("items", []).append(item)
        _save_json(self._path, payload)
        return item

    def verify(self) -> list[int]:
        """Return ids whose body fails the sha256 integrity check.

        A stored copy may legitimately be the truncated view of a larger
        source output: it verifies against ``sha256_stored`` (its own
        retained paper) while ``sha256`` stays available for full-text
        provenance binding. Only copies matching neither persist as bad.
        """
        bad = []
        for item in self._load().get("items", []):
            text = str(item.get("body", ""))
            stored = hashlib.sha256(text.encode()).hexdigest()
            if item.get("sha256_stored") and stored == item.get("sha256_stored"):
                continue
            if item.get("sha256") and stored == item.get("sha256"):
                continue
            if item.get("sha256") or item.get("sha256_stored"):
                bad.append(int(item.get("id", 0)))
        return bad

    def gc(self, valid_findings: set[int] | None = None) -> int:
        """Drop evidence for findings no longer present; returns removed."""
        payload = self._load()
        items = payload.get("items", [])
        if valid_findings is None:
            try:
                valid_findings = {n.node_id for n in _ctx().ExplorationGraph(self.task_id).list("finding")}
            except Exception:
                return 0
        kept = [i for i in items if int(i.get("finding_id", 0)) in valid_findings]
        removed = len(items) - len(kept)
        if removed:
            payload["items"] = kept
            _save_json(self._path, payload)
        return removed

    def for_finding(self, finding_id: int) -> list[dict]:
        """Return evidence attached to one finding."""
        return [i for i in self._load().get("items", []) if int(i.get("finding_id", 0)) == int(finding_id)]

    def raw(self, evidence_id: int, offset: int = 0, length: int = 8192) -> dict:
        """Read the full raw body from the content-addressed blob store."""
        item = next((i for i in self._load().get("items", []) if int(i.get("id", 0)) == int(evidence_id)), None)
        if item is None:
            raise KeyError(f"unknown evidence: {evidence_id}")
        digest = str(item.get("blob_sha256", "") or "")
        if not digest:
            raise KeyError(f"evidence has no raw blob: {evidence_id}")
        from modules.loop import evidence_blobs

        return evidence_blobs.read(self.task_id, digest, offset=offset, length=length)

    def read(self, evidence_id: int, offset: int = 0, length: int = 8192) -> dict:
        """Read one evidence body in bounded byte ranges.

        Port of the ranged evidence download: large PoCs and captured
        bodies are served in chunks so a report or an operator can page
        through them without loading everything at once.

        Args:
            evidence_id: Evidence record id.
            offset: Byte offset to start from (clamped to >= 0).
            length: Maximum bytes returned (clamped to 1..8192).

        Returns:
            Dict with id, finding_id, kind, sha256, total, offset,
            length and chunk.

        Raises:
            KeyError: Unknown evidence id.
        """
        item = next((i for i in self._load().get("items", []) if int(i.get("id", 0)) == int(evidence_id)), None)
        if item is None:
            raise KeyError(f"unknown evidence: {evidence_id}")
        body = str(item.get("body", ""))
        start = max(0, int(offset or 0))
        size = max(1, min(8192, int(length or 8192)))
        chunk = body[start : start + size]
        return {
            "id": int(evidence_id),
            "finding_id": int(item.get("finding_id", 0)),
            "kind": str(item.get("kind", "")),
            "sha256": str(item.get("sha256", "")),
            "total": len(body),
            "offset": start,
            "length": len(chunk),
            "chunk": chunk,
        }

    def export(self, path: str) -> str:
        """Dump vault to a file for the report pipeline."""
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(self._load().get("items", []), indent=2, ensure_ascii=False))
        return str(dest)

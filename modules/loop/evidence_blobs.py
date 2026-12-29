"""Content-addressed raw evidence blobs with per-task indexes and checksums.

Full PoC output and captured bodies are staged atomically under a shared SHA-256
blob tree; task indexes record which findings reference each blob. The inline
evidence vault keeps the short preview, while the blob store preserves the
complete original bytes so verification, download and task archives never lose
the tail.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from core.atomic_store import update_json
from core.paths import realpath_within_base
from modules.loop.paths import load_json, save_json

BASE_DIR = Path(__file__).resolve().parent.parent.parent / "sessions" / "evidence_blobs"
MAX_BLOB_BYTES = 64 * 1024 * 1024
DEFAULT_GC_GRACE_SEC = 86400.0
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")
_LOCK = threading.Lock()


def _now() -> float:
    """Return current epoch seconds."""
    return time.time()


def _task_slug(task_id: str) -> str:
    """Return a safe task index segment."""
    clean = re.sub(r"[^A-Za-z0-9_.-]", "_", str(task_id or "shared"))[:80]
    return clean.strip(".") or "shared"


def _base(base_dir: Path | str | None = None) -> Path:
    """Resolve the blob store root."""
    root = Path(base_dir) if base_dir is not None else BASE_DIR
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        root.chmod(0o700)
    except OSError:
        pass
    return Path(os.path.realpath(str(root)))


def _blob_path(sha256: str, root: Path | None = None) -> Path:
    """Resolve one content-addressed blob path after validating the hash."""
    digest = str(sha256 or "").strip().lower()
    if not SHA_RE.fullmatch(digest):
        raise ValueError("invalid blob hash")
    base = _base(root)
    try:
        return Path(realpath_within_base(str(base), f"blobs/{digest[:2]}/{digest}.bin"))
    except PermissionError as exc:
        raise ValueError("invalid blob path") from exc


def _index_path(task_id: str, root: Path | None = None) -> Path:
    """Resolve the task blob index path."""
    base = _base(root)
    tasks = base / "tasks"
    tasks.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        return Path(realpath_within_base(str(tasks), f"{_task_slug(task_id)}.json"))
    except PermissionError as exc:
        raise ValueError("invalid blob index path") from exc


def _load_index(task_id: str, root: Path | None = None) -> dict[str, Any]:
    """Load one task's blob index."""
    doc = load_json(_index_path(task_id, root), {"blobs": {}})
    if not isinstance(doc, dict):
        return {"blobs": {}}
    if not isinstance(doc.get("blobs"), dict):
        doc["blobs"] = {}
    return doc


def _save_index(task_id: str, doc: dict[str, Any], root: Path | None = None) -> None:
    """Persist one task's blob index atomically."""
    save_json(_index_path(task_id, root), doc)


def _stage_write(path: Path, data: bytes) -> None:
    """Write bytes atomically to a blob path if it does not exist yet."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    if path.exists():
        if _hash_file(path) != path.stem:
            raise ValueError(f"existing blob failed checksum: {path.stem}")
        try:
            os.utime(path, None)
        except OSError:
            pass
        return
    fd, tmp = tempfile.mkstemp(prefix=".blob-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        try:
            dir_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _hash_file(path: Path) -> str:
    """Return the SHA-256 hex digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def put(
    task_id: str,
    data: bytes | str,
    *,
    kind: str = "raw",
    content_type: str = "",
    source: str = "",
    finding_id: int = 0,
    expected_sha256: str = "",
    meta: dict | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Store a raw body by content hash and link it to a task/finding.

    Args:
        task_id: Task owning the evidence.
        data: Bytes or text body.
        kind: Evidence kind label (poc, request, response, note).
        content_type: Optional MIME type.
        source: Provenance label (tool name, traffic digest, ...).
        finding_id: Optional finding node id to link.
        expected_sha256: When set, reject a body whose digest differs.
        meta: Optional extra metadata.
        root: Optional test root override.

    Returns:
        Blob metadata record.

    Raises:
        ValueError: Empty/oversized body, hash mismatch or bad expected hash.
    """
    raw = data.encode("utf-8", errors="replace") if isinstance(data, str) else bytes(data or b"")
    if not raw:
        raise ValueError("blob body is empty")
    if len(raw) > MAX_BLOB_BYTES:
        raise ValueError("blob exceeds size cap")
    digest = hashlib.sha256(raw).hexdigest()
    wanted = str(expected_sha256 or "").strip().lower()
    if wanted and wanted != digest:
        raise ValueError("blob checksum mismatch")
    path = _blob_path(digest, root)
    with _LOCK:
        _stage_write(path, raw)
        now = _now()
        task = str(task_id or "")
        box: dict[str, Any] = {}

        def _mutate(doc: dict) -> None:
            blobs = doc.setdefault("blobs", {})
            record = blobs.get(digest) or {
                "id": digest[:16],
                "sha256": digest,
                "bytes": len(raw),
                "kind": str(kind or "raw")[:40],
                "content_type": str(content_type or "")[:100],
                "created": now,
                "sources": [],
                "findings": [],
                "meta": {},
            }
            record["bytes"] = len(raw)
            record["updated"] = now
            if kind and not record.get("kind"):
                record["kind"] = str(kind)[:40]
            if content_type:
                record["content_type"] = str(content_type)[:100]
            if source and source not in record["sources"]:
                record["sources"].append(str(source)[:200])
            if finding_id:
                fid = int(finding_id)
                if fid not in record["findings"]:
                    record["findings"].append(fid)
            if meta:
                record["meta"].update({str(k): v for k, v in dict(meta).items()})
            blobs[digest] = record
            box["record"] = dict(record)

        if task:
            update_json(_index_path(task, root), _mutate, {"blobs": {}})
            return dict(box["record"])
        # Without a task index the blob still exists content-addressed.
        return {
            "id": digest[:16],
            "sha256": digest,
            "bytes": len(raw),
            "kind": str(kind or "raw")[:40],
            "content_type": str(content_type or "")[:100],
            "created": _now(),
            "updated": _now(),
            "sources": [str(source)[:200]] if source else [],
            "findings": [int(finding_id)] if finding_id else [],
            "meta": dict(meta or {}),
        }


def link_finding(task_id: str, sha256: str, finding_id: int, root: Path | None = None) -> dict[str, Any]:
    """Link an existing blob to a finding in one task index."""
    digest = str(sha256 or "").strip().lower()
    if not SHA_RE.fullmatch(digest):
        raise ValueError("invalid blob hash")
    box: dict[str, Any] = {}

    def _mutate(doc: dict) -> None:
        blobs = doc.setdefault("blobs", {})
        record = blobs.get(digest)
        if record is None:
            raise KeyError(f"unknown blob: {digest[:16]}")
        fid = int(finding_id)
        if fid and fid not in record.setdefault("findings", []):
            record["findings"].append(fid)
        record["updated"] = _now()
        box["record"] = dict(record)

    update_json(_index_path(task_id, root), _mutate, {"blobs": {}})
    return box.get("record", {})


def _record(task_id: str, sha256: str, root: Path | None = None) -> dict[str, Any]:
    """Return one task index record or {}."""
    digest = str(sha256 or "").strip().lower()
    return dict(_load_index(task_id, root).get("blobs", {}).get(digest) or {})


def list_blobs(
    task_id: str,
    *,
    finding_id: int = 0,
    kind: str = "",
    limit: int = 200,
    root: Path | None = None,
) -> list[dict[str, Any]]:
    """List blobs referenced by one task index, newest first."""
    rows = list(_load_index(task_id, root).get("blobs", {}).values())
    if finding_id:
        rows = [row for row in rows if int(finding_id) in [int(x) for x in row.get("findings", []) or []]]
    if kind:
        rows = [row for row in rows if str(row.get("kind", "")).lower() == str(kind).lower()]
    rows.sort(key=lambda row: (float(row.get("updated", row.get("created", 0.0)) or 0.0), str(row.get("sha256", ""))), reverse=True)
    return [dict(row) for row in rows[: max(1, min(1000, int(limit or 200)))]]


def for_finding(task_id: str, finding_id: int, root: Path | None = None) -> list[dict[str, Any]]:
    """List blob records linked to one finding."""
    return list_blobs(task_id, finding_id=int(finding_id), root=root)


def metadata(task_id: str, sha256: str, root: Path | None = None) -> dict[str, Any] | None:
    """Return one blob metadata record, or None when unknown."""
    try:
        record = _record(task_id, sha256, root)
    except ValueError:
        return None
    return record or None


def verify(sha256: str, root: Path | None = None) -> dict[str, Any]:
    """Verify one blob's existence, size and SHA-256 checksum."""
    digest = str(sha256 or "").strip().lower()
    if not SHA_RE.fullmatch(digest):
        return {"ok": False, "error": "invalid hash"}
    try:
        path = _blob_path(digest, root)
    except ValueError:
        return {"ok": False, "error": "invalid hash"}
    if not path.exists():
        return {"ok": False, "error": "missing blob", "sha256": digest}
    actual = _hash_file(path)
    return {"ok": actual == digest, "sha256": digest, "actual": actual, "bytes": path.stat().st_size}


def fetch(task_id: str, sha256: str, root: Path | None = None) -> dict[str, Any] | None:
    """Return metadata and full raw bytes for one blob, verifying checksum."""
    record = metadata(task_id, sha256, root)
    if record is None:
        return None
    check = verify(record.get("sha256", ""), root)
    if not check.get("ok"):
        return None
    try:
        data = _blob_path(record["sha256"], root).read_bytes()
    except (OSError, ValueError):
        return None
    return {"metadata": record, "data": data}


def read(task_id: str, sha256: str, offset: int = 0, length: int = 8192, root: Path | None = None) -> dict[str, Any]:
    """Read one blob in bounded byte ranges with full checksum verification."""
    record = metadata(task_id, sha256, root)
    if record is None:
        raise KeyError(f"unknown blob: {sha256}")
    check = verify(record["sha256"], root)
    if not check.get("ok"):
        raise ValueError(f"blob checksum mismatch: {record['sha256']}")
    path = _blob_path(record["sha256"], root)
    if path.stat().st_size > MAX_BLOB_BYTES:
        raise ValueError("blob exceeds size cap")
    raw = path.read_bytes()
    start = max(0, int(offset or 0))
    size = max(1, min(MAX_BLOB_BYTES, int(length or 8192)))
    chunk = raw[start : start + size]
    return {
        "id": record.get("id", ""),
        "sha256": record["sha256"],
        "kind": record.get("kind", ""),
        "content_type": record.get("content_type", ""),
        "total": len(raw),
        "offset": start,
        "length": len(chunk),
        "chunk": chunk.decode("utf-8", errors="replace"),
        "eof": start + len(chunk) >= len(raw),
    }


def export_task(task_id: str, root: Path | None = None) -> dict[str, bytes]:
    """Return all blobs referenced by one task keyed by safe filename."""
    out: dict[str, bytes] = {}
    for record in list_blobs(task_id, limit=1000, root=root):
        digest = str(record.get("sha256", ""))
        if not SHA_RE.fullmatch(digest):
            continue
        try:
            path = _blob_path(digest, root)
            if path.exists():
                out[f"{digest}.bin"] = path.read_bytes()
        except (OSError, ValueError):
            continue
    return out


def import_blob(task_id: str, name: str, data: bytes, root: Path | None = None) -> int:
    """Import one archived blob, verifying the hash encoded in its filename."""
    clean = Path(str(name or "")).name
    if not _SAFE_NAME.fullmatch(clean) or clean in (".", ".."):
        return 0
    expected = clean[: -len(".bin")] if clean.endswith(".bin") else ""
    if expected and not SHA_RE.fullmatch(expected):
        expected = ""
    try:
        put(
            task_id,
            data,
            kind="archived",
            source="task_archive",
            expected_sha256=expected,
            root=root,
        )
        return 1
    except ValueError:
        return 0


def gc(task_id: str = "", valid_findings: set[int] | None = None, grace_sec: float = DEFAULT_GC_GRACE_SEC, root: Path | None = None) -> int:
    """Drop unreferenced task index entries, then reap expired shared blobs."""
    removed = 0
    base = _base(root)
    tasks_dir = base / "tasks"
    cutoff = _now() - max(0.0, float(grace_sec))
    referenced: set[str] = set()
    indexes: list[Path] = []
    if tasks_dir.exists():
        if task_id:
            candidate = _index_path(task_id, root)
            indexes = [candidate] if candidate.exists() else []
        else:
            indexes = list(tasks_dir.glob("*.json"))
    for path in indexes:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        blobs = doc.get("blobs") or {}
        keep: dict[str, Any] = {}
        for digest, record in blobs.items():
            findings = [int(x) for x in record.get("findings", []) or []]
            if valid_findings is not None and (not findings or not any(f in valid_findings for f in findings)):
                removed += 1
                continue
            keep[digest] = record
            referenced.add(digest)
        if keep != blobs:
            try:
                path.write_text(json.dumps({"blobs": keep}, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
    # Reap only when running a full-store GC (no task-scoped filter).
    if not task_id and valid_findings is not None:
        blobs_dir = base / "blobs"
        if blobs_dir.exists():
            for path in blobs_dir.glob("*/*.bin"):
                if path.stem in referenced:
                    continue
                try:
                    if path.stat().st_mtime < cutoff:
                        path.unlink()
                except OSError:
                    continue
    return removed


def stats(task_id: str = "", root: Path | None = None) -> dict[str, Any]:
    """Return blob counts, bytes and verification health."""
    if task_id:
        records = list_blobs(task_id, limit=1000, root=root)
        total = sum(int(row.get("bytes", 0) or 0) for row in records)
        bad = [row["sha256"] for row in records if not verify(row.get("sha256", ""), root).get("ok")]
        return {"task_id": task_id, "blobs": len(records), "bytes": total, "bad": bad}
    base = _base(root)
    paths = list((base / "blobs").glob("*/*.bin")) if (base / "blobs").exists() else []
    return {
        "blobs": len(paths),
        "bytes": sum(path.stat().st_size for path in paths),
        "tasks": len(list((base / "tasks").glob("*.json"))) if (base / "tasks").exists() else 0,
    }


__all__ = [
    "BASE_DIR",
    "DEFAULT_GC_GRACE_SEC",
    "MAX_BLOB_BYTES",
    "export_task",
    "fetch",
    "for_finding",
    "gc",
    "import_blob",
    "link_finding",
    "list_blobs",
    "metadata",
    "put",
    "read",
    "stats",
    "verify",
]

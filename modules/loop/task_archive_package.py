"""Self-contained ``.tar.zst`` task archives with background jobs.

A package freezes the task record, exploration graph, conversations, traffic
(including raw wire blobs), evidence snapshots, NoA archives and raw LLM
records into one content-hashed tar.zst archive. Archive, restore and delete
run as persisted background jobs the console polls for progress.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tarfile
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from core.atomic_store import append_jsonl, update_json, write_bytes_atomic
from core.errors import SecurityViolation
from core.paths import realpath_contained, realpath_within_base
from modules.loop.paths import load_json, save_json, store_path

ARCHIVE_VERSION = 1
MAX_MEMBERS = 10_000
MAX_EXTRACT_BYTES = 256 * 1024 * 1024
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
ACTION_STATES = {"archive": "archiving", "restore": "restoring", "delete": "deleting"}
_JOB_LOCK = threading.Lock()
_RUNNING: set[str] = set()
_WORKER_LOCK = threading.Lock()
_WORKER_STARTED = False


def _now() -> float:
    """Return current epoch seconds."""
    return time.time()


def _slug(value: str) -> str:
    """Return one safe path segment."""
    clean = re.sub(r"[^A-Za-z0-9_.-]", "_", str(value or "shared"))[:80]
    clean = clean.strip(".") or "shared"
    return clean


def archive_root() -> Path:
    """Return the task package directory, creating it lazily."""
    root = store_path("archives/tasks")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        root.chmod(0o700)
    except OSError:
        pass
    return root


def jobs_path() -> Path:
    """Return the persisted archive-job ledger path."""
    return store_path("task_archive_jobs.json")


def package_path(archive_id: str, task_id: str) -> Path:
    """Return the package path for one archive job."""
    if not SAFE_ID_RE.fullmatch(str(archive_id or "")):
        raise ValueError("invalid archive id")
    root = archive_root()
    try:
        return Path(realpath_within_base(str(root), f"task-{_slug(task_id)}-{archive_id}.tar.zst"))
    except SecurityViolation as exc:
        raise ValueError("invalid archive package path") from exc


def _job_doc() -> dict[str, Any]:
    """Load the job ledger."""
    doc = load_json(jobs_path(), {"seq": 0, "jobs": []})
    if not isinstance(doc, dict):
        return {"seq": 0, "jobs": []}
    doc.setdefault("seq", 0)
    doc.setdefault("jobs", [])
    return doc


def _save_job(doc: dict[str, Any]) -> None:
    """Persist the job ledger atomically."""
    save_json(jobs_path(), doc)


def _update_job(job_id: str, **fields: Any) -> dict[str, Any] | None:
    """Update one job under the file lock and return it."""
    result: dict[str, Any] = {}

    def _mutate(doc: dict) -> None:
        doc.setdefault("jobs", [])
        for index, job in enumerate(doc["jobs"]):
            if job.get("id") == job_id:
                job.update(fields)
                job["updated"] = _now()
                doc["jobs"][index] = job
                result["job"] = dict(job)
                return

    update_json(jobs_path(), _mutate, {"seq": 0, "jobs": []})
    return result.get("job")


def _progress(job_id: str, step: str, progress: int) -> None:
    """Record one progress step on a job."""
    _update_job(job_id, step=step, progress=max(0, min(100, int(progress))))


def list_jobs(limit: int = 100) -> list[dict[str, Any]]:
    """List archive jobs newest first."""
    jobs = list(_job_doc().get("jobs", []))
    jobs.sort(key=lambda row: float(row.get("created", 0.0) or 0.0), reverse=True)
    return jobs[: max(1, min(500, int(limit or 100)))]


def get_job(job_id: str) -> dict[str, Any] | None:
    """Return one job or None."""
    for job in _job_doc().get("jobs", []):
        if job.get("id") == job_id:
            return dict(job)
    return None


def list_packages() -> list[dict[str, Any]]:
    """List completed archive packages currently on disk."""
    out: list[dict[str, Any]] = []
    for job in _job_doc().get("jobs", []):
        if job.get("action") != "archive" or job.get("state") != "done":
            continue
        path = Path(str(job.get("path", "") or ""))
        if path.exists():
            out.append(dict(job))
    out.sort(key=lambda row: float(row.get("created", 0.0) or 0.0), reverse=True)
    return out


def submit(action: str, task_id: str = "", archive_id: str = "", path: str = "", *, background: bool = True) -> dict[str, Any]:
    """Create and optionally launch one background archive job.

    Args:
        action: ``archive``, ``restore`` or ``delete``.
        task_id: Source/destination task identifier.
        archive_id: Existing archive id for restore/delete.
        path: Optional explicit package path for restore/delete.
        background: Spawn the daemon worker immediately.

    Returns:
        The persisted job record.

    Raises:
        ValueError: Unknown action or missing target.
    """
    clean_action = str(action or "").strip().lower()
    if clean_action not in ACTION_STATES:
        raise ValueError(f"unknown archive action: {action}")
    clean_task = str(task_id or "").strip()
    clean_archive = str(archive_id or "").strip() or Path(str(path or "")).stem
    if clean_action == "archive" and not clean_task:
        raise ValueError("task is required for archive")
    if clean_action in ("restore", "delete") and not str(path or "").strip() and not clean_archive:
        raise ValueError("archive_id or path is required")
    box: dict[str, Any] = {}

    def _create(doc: dict) -> None:
        seq = int(doc.get("seq", 0) or 0) + 1
        doc["seq"] = seq
        job = {
            "id": f"a{seq:06d}",
            "action": clean_action,
            "task_id": clean_task,
            "source_archive": clean_archive if clean_action == "restore" else "",
            "archive_id": clean_archive if clean_action == "delete" else "",
            "requested_path": str(path or ""),
            "state": "queued",
            "step": "queued",
            "progress": 0,
            "created": _now(),
            "updated": _now(),
            "error": "",
            "warnings": [],
        }
        doc.setdefault("jobs", []).append(job)
        box["job"] = dict(job)

    update_json(jobs_path(), _create, {"seq": 0, "jobs": []})
    job = box["job"]
    if background:
        _start_worker()
        threading.Thread(target=run_job, args=(job["id"],), daemon=True, name=f"task-archive-{job['id']}").start()
    return job


def wait_job(job_id: str, timeout: float = 30.0) -> dict[str, Any] | None:
    """Wait until a job reaches a terminal state."""
    deadline = time.time() + max(0.1, float(timeout))
    while time.time() < deadline:
        job = get_job(job_id)
        if job and job.get("state") in ("done", "failed"):
            return job
        time.sleep(0.05)
    return get_job(job_id)


def _ensure_worker() -> None:
    """Attach the root logger ring for archive job visibility once."""
    try:
        from modules.loop import log_tail

        log_tail.install()
    except Exception:
        pass


def _start_worker() -> None:
    """Mark the archive worker initialized."""
    global _WORKER_STARTED
    with _WORKER_LOCK:
        _WORKER_STARTED = True
    _ensure_worker()


def _wire_records(task_id: str, traffic: list[dict]) -> dict[str, bytes]:
    """Read raw wire blobs for truncated traffic records."""
    try:
        from modules.wire_capture import WireStore

        store = WireStore(task_id)
    except Exception:
        return {}
    out: dict[str, bytes] = {}
    for record in traffic:
        if not record.get("truncated"):
            continue
        digest = str(record.get("digest", "") or "")
        if not digest or digest in out:
            continue
        raw = store.fetch(digest)
        if raw is not None:
            out[digest] = raw.encode("utf-8", errors="replace")
    return out


def _blob_files(task_id: str) -> dict[str, bytes]:
    """Read content-addressed evidence blobs for a task when available."""
    try:
        from modules.loop import evidence_blobs

        return evidence_blobs.export_task(task_id)
    except Exception:
        return {}


def _collect_payload(task_id: str) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Gather every archived artefact in memory."""
    from modules.lazy_loop import ActivityLog, ExplorationGraph, TodoStore, TrafficLog

    store = None
    try:
        from modules.lazy_loop import TaskStore

        store = TaskStore()
    except Exception:
        store = None
    record = (store.get(task_id) if store is not None else None) or {"task_id": task_id}
    graph = ExplorationGraph(task_id)
    graph_doc = {
        "seq": max(graph._seq, max(graph.nodes, default=0)),
        "nodes": [asdict(node) for node in graph.nodes.values()],
        "edges": [asdict(edge) for edge in graph.edges],
        "anchors": list(graph.anchors),
    }
    activity = ActivityLog(task_id).read(5000)
    todos = TodoStore(task_id).as_list()
    traffic = TrafficLog(task_id).read(5000)
    wires = _wire_records(task_id, traffic)
    llm_records = []
    try:
        from modules.lazy_loop import LlmPool

        llm_records = LlmPool().raw_records(1000, task_id=task_id)
    except Exception:
        llm_records = []
    evidence_items: list[dict] = []
    try:
        from modules.loop import evidence_store as loop_evidence

        evidence_items = list(loop_evidence.EvidenceStore(task_id)._load().get("items", []) or [])
    except Exception:
        evidence_items = []
    evidence_files = _blob_files(task_id)
    convo_path = store_path(f"convo_{task_id}.json")
    convo_bytes = convo_path.read_bytes() if convo_path.exists() else b""
    files: dict[str, bytes] = {}
    for digest, raw in wires.items():
        files[f"files/traffic/{digest}.bin"] = raw
    for name, raw in evidence_files.items():
        safe = _slug(name)
        files[f"files/evidence/{safe}"] = raw
    noa_archives: list[dict] = []
    try:
        from modules.loop import noa

        for meta in noa.list_archives(task_id, limit=200):
            if meta.get("legacy"):
                continue
            try:
                full = noa.get_archive(task_id, str(meta.get("id", "")))
            except Exception:
                continue
            noa_archives.append(full)
            files[f"files/noa/archive_{meta['id']}.json"] = json.dumps(full, ensure_ascii=False).encode("utf-8")
    except Exception:
        noa_archives = []
    reports: list[str] = []
    try:
        for pattern in (f"report_{task_id}*", f"archive_{task_id}_*"):
            for match in sorted(store_path(".").glob(pattern)):
                if match.is_file():
                    files[f"files/reports/{match.name}"] = match.read_bytes()
                    reports.append(match.name)
    except Exception:
        reports = []
    counts = {
        "nodes": len(graph_doc["nodes"]),
        "facts": sum(1 for node in graph_doc["nodes"] if node.get("kind") == "fact"),
        "findings": sum(1 for node in graph_doc["nodes"] if node.get("kind") == "finding"),
        "activity": len(activity),
        "traffic": len(traffic),
        "wire_blobs": len(wires),
        "evidence": len(evidence_items),
        "evidence_blobs": len(evidence_files),
        "llm_records": len(llm_records),
        "noa_archives": len(noa_archives),
        "reports": len(reports),
        "conversations": 1 if convo_bytes else 0,
    }
    payload = {
        "manifest": {
            "version": ARCHIVE_VERSION,
            "task_id": task_id,
            "created": _now(),
            "counts": counts,
        },
        "task.json": record,
        "graph.json": graph_doc,
        "activity.jsonl": activity,
        "todos.json": todos,
        "traffic.jsonl": traffic,
        "evidence.json": evidence_items,
        "llm.jsonl": llm_records,
        "convo.json": convo_bytes.decode("utf-8", errors="replace") if convo_bytes else "",
        "counts": counts,
    }
    return payload, files


def _bytes_of(value: Any) -> bytes:
    """Encode one payload value as deterministic JSON bytes."""
    return json.dumps(value, ensure_ascii=False, indent=2, default=str).encode("utf-8")


def _add_bytes(archive: tarfile.TarFile, name: str, data: bytes) -> None:
    """Add one in-memory regular file to the tar stream."""
    info = tarfile.TarInfo(name=name)
    info.size = len(data)
    info.mtime = int(_now())
    info.mode = 0o600
    archive.addfile(info, io.BytesIO(data))


def _write_package(path: Path, payload: dict[str, Any], files: dict[str, bytes]) -> dict[str, Any]:
    """Write the deterministic tar.zst package and return checksums."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.tmp-{threading.get_ident()}")
    uncompressed = 0
    member_hashes: dict[str, str] = {}
    try:
        with tarfile.open(tmp, "w:zst") as archive:
            for name in ("task.json", "graph.json", "activity.jsonl", "todos.json",
                         "traffic.jsonl", "evidence.json", "llm.jsonl", "convo.json", "counts.json"):
                key = name[: -len(".json")] if name.endswith(".json") else name
                if name == "counts.json":
                    data = _bytes_of(payload["counts"])
                elif name == "convo.json":
                    data = str(payload.get("convo.json", "")).encode("utf-8")
                elif name == "activity.jsonl":
                    data = "\n".join(json.dumps(row, ensure_ascii=False, default=str) for row in payload["activity.jsonl"]).encode("utf-8")
                elif name == "traffic.jsonl":
                    data = "\n".join(json.dumps(row, ensure_ascii=False, default=str) for row in payload["traffic.jsonl"]).encode("utf-8")
                elif name == "llm.jsonl":
                    data = "\n".join(json.dumps(row, ensure_ascii=False, default=str) for row in payload["llm.jsonl"]).encode("utf-8")
                else:
                    data = _bytes_of(payload.get(key) if key in payload else payload.get(name))
                _add_bytes(archive, name, data)
                uncompressed += len(data)
                member_hashes[name] = hashlib.sha256(data).hexdigest()
            for name in sorted(files):
                data = files[name]
                if not _safe_member(name):
                    continue
                _add_bytes(archive, name, data)
                uncompressed += len(data)
                member_hashes[name] = hashlib.sha256(data).hexdigest()
            manifest = dict(payload["manifest"])
            manifest["files"] = member_hashes
            manifest_bytes = _bytes_of(manifest)
            _add_bytes(archive, "manifest.json", manifest_bytes)
            uncompressed += len(manifest_bytes)
        tmp.replace(path)
        try:
            path.chmod(0o600)
        except OSError:
            pass
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return {"sha256": digest, "original_bytes": uncompressed, "compressed_bytes": path.stat().st_size}
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _safe_member(name: str) -> bool:
    """Reject absolute, parent-traversal and symlink-like member names."""
    text = str(name or "").replace("\\", "/")
    if not text or text.startswith("/") or text.endswith("/"):
        return False
    parts = text.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    return True


def _read_package(path: Path) -> tuple[dict[str, bytes], dict[str, Any]]:
    """Read and validate one package, enforcing member and byte caps."""
    out: dict[str, bytes] = {}
    total = 0
    count = 0
    try:
        with tarfile.open(path, "r:zst") as archive:
            for member in archive:
                count += 1
                if count > MAX_MEMBERS:
                    raise ValueError("archive has too many members")
                if not member.isfile() or not _safe_member(member.name):
                    raise ValueError(f"unsafe archive member: {member.name}")
                if member.size < 0 or total + member.size > MAX_EXTRACT_BYTES:
                    raise ValueError("archive exceeds extraction size limit")
                handle = archive.extractfile(member)
                if handle is None:
                    raise ValueError(f"unreadable archive member: {member.name}")
                data = handle.read()
                total += len(data)
                out[member.name] = data
    except (tarfile.TarError, OSError) as exc:
        raise ValueError(f"invalid archive package: {exc}") from exc
    try:
        manifest = json.loads(out.get("manifest.json", b"{}").decode("utf-8"))
    except ValueError as exc:
        raise ValueError("archive manifest is missing or invalid") from exc
    verify_package_manifest(out, manifest)
    return out, manifest


def verify_package_manifest(files: dict[str, bytes], manifest: dict[str, Any]) -> dict[str, Any]:
    """Verify every manifest file checksum against the extracted bytes."""
    expected = manifest.get("files") or {}
    checked = 0
    for name, digest in expected.items():
        if name == "manifest.json":
            continue
        data = files.get(str(name))
        if data is None:
            raise ValueError(f"archive member missing: {name}")
        if hashlib.sha256(data).hexdigest() != str(digest):
            raise ValueError(f"archive checksum mismatch: {name}")
        checked += 1
    return {"verified": checked, "files": len(files)}


def _json_lines(raw: bytes) -> list[dict]:
    """Parse JSONL bytes, skipping malformed rows."""
    rows: list[dict] = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            rows.append(value)
    return rows


def _restore_into_task(files: dict[str, bytes], manifest: dict[str, Any]) -> dict[str, Any]:
    """Create a new task from package bytes and return the restore summary."""
    from modules.lazy_loop import ActivityLog, TaskStore, TodoStore
    from modules.loop import evidence_blobs, noa
    from modules.loop.paths import save_json as _save

    task = json.loads(files.get("task.json", b"{}").decode("utf-8"))
    graph = json.loads(files.get("graph.json", b"{}").decode("utf-8"))
    store = TaskStore()
    goal = str(task.get("goal", "restored"))[:500] or "restored"
    created = store.create(goal, str(task.get("description", "") or "restored from archive"))
    new_id = created.task_id
    for item in task.get("scope", []) or []:
        try:
            store.add_scope(new_id, str(item.get("kind", "")), str(item.get("value", "")), str(item.get("reason", "restored")))
        except (KeyError, ValueError):
            continue
    for item in task.get("constraints", []) or []:
        try:
            store.add_constraint(new_id, str(item.get("type", "deny")), str(item.get("text", "")), str(item.get("scope", "both")))
        except (KeyError, ValueError):
            continue
    fields: dict[str, Any] = {}
    for key in ("source_task_ids", "category", "companies", "skills", "skills_auto", "llm_chain", "turbo"):
        if key in task:
            fields[key] = task[key]
    if fields:
        store.set_fields(new_id, fields)
    graph_doc = {
        "seq": max(int(graph.get("seq", 0) or 0), max((int(n.get("node_id", 0) or 0) for n in graph.get("nodes", [])), default=0)),
        "nodes": list(graph.get("nodes", []) or []),
        "edges": list(graph.get("edges", []) or []),
        "anchors": list(graph.get("anchors", []) or []),
    }
    _save(store_path(f"exp_{new_id}.json"), graph_doc)
    todos = json.loads(files.get("todos.json", b"[]").decode("utf-8") or "[]")
    if todos:
        try:
            TodoStore(new_id).replace(todos)
        except Exception:
            pass
    traffic_rows = _json_lines(files.get("traffic.jsonl", b""))
    if traffic_rows:
        target = store_path(f"traffic_{new_id}.jsonl")
        append_jsonl(target, traffic_rows[:20000])
    wire_count = 0
    try:
        from modules.wire_capture import WireStore

        wire_store = WireStore(new_id)
        for name, data in files.items():
            if not name.startswith("files/traffic/") or not name.endswith(".bin"):
                continue
            digest = Path(name).stem
            if wire_store.capture(digest, data.decode("utf-8", errors="replace")):
                wire_count += 1
    except Exception:
        wire_count = 0
    evidence = json.loads(files.get("evidence.json", b"[]").decode("utf-8") or "[]")
    if evidence:
        _save(store_path(f"evidence_{new_id}.json"), {"seq": max((int(i.get("id", 0) or 0) for i in evidence), default=0), "items": evidence})
    blob_count = 0
    for name, data in files.items():
        if name.startswith("files/evidence/"):
            try:
                blob_count += int(evidence_blobs.import_blob(new_id, Path(name).name, data) or 0)
            except Exception:
                pass
    noa_count = 0
    for name, data in files.items():
        if not name.startswith("files/noa/") or not name.endswith(".json"):
            continue
        try:
            record = json.loads(data.decode("utf-8"))
            record["task_id"] = new_id
            aid = str(record.get("id", ""))
            if not aid:
                continue
            target = noa._archive_file(new_id, aid)
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            write_bytes_atomic(target, json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8"))
            noa_count += 1
        except Exception:
            continue
    convo = files.get("convo.json", b"").decode("utf-8", errors="replace").strip()
    if convo:
        try:
            json.loads(convo)
            _save(store_path(f"convo_{new_id}.json"), json.loads(convo))
        except ValueError:
            pass
    report_count = 0
    for name, data in files.items():
        if not name.startswith("files/reports/"):
            continue
        try:
            target = store_path(f"restored_{new_id}_{Path(name).name}")
            target.write_bytes(data)
            report_count += 1
        except Exception:
            continue
    llm_rows = _json_lines(files.get("llm.jsonl", b""))
    if llm_rows:
        restored_llm = []
        for row in llm_rows[:10000]:
            entry = dict(row)
            entry["task_id"] = new_id
            restored_llm.append(entry)
        append_jsonl(store_path("llm_raw.jsonl"), restored_llm)
    ActivityLog(new_id).emit(
        "engine", "archive", f"restored from package of {manifest.get('task_id', '')} (nodes={len(graph_doc['nodes'])})"
    )
    return {
        "new_task_id": new_id,
        "nodes": len(graph_doc["nodes"]),
        "traffic": len(traffic_rows),
        "wire_blobs": wire_count,
        "evidence": len(evidence),
        "evidence_blobs": blob_count,
        "noa_archives": noa_count,
        "llm_records": len(llm_rows),
        "reports": report_count,
    }


def _resolve_job_package(job: dict[str, Any]) -> Path:
    """Validate and resolve the package path attached to a restore/delete job."""
    raw = str(job.get("requested_path", "") or "").strip()
    archive_id = str(job.get("source_archive", "") or job.get("archive_id", "") or "").strip()
    root = archive_root()
    root_real = os.path.realpath(str(root))
    if raw:
        requested = Path(raw)
        if not requested.name.endswith(".tar.zst"):
            raise ValueError("invalid archive package name")
        try:
            if requested.is_absolute():
                candidate = Path(realpath_contained(str(requested), root_real))
            else:
                candidate = Path(realpath_within_base(root_real, requested.name))
        except SecurityViolation as exc:
            raise ValueError("package path escapes the archive root") from exc
        if str(candidate.parent) != root_real or not candidate.name.endswith(".tar.zst"):
            raise ValueError("package path escapes the archive root")
    else:
        if not SAFE_ID_RE.fullmatch(archive_id):
            raise ValueError("invalid archive id")
        matches = sorted(root.glob(f"task-*-{archive_id}.tar.zst"))
        if not matches:
            raise ValueError(f"archive package not found: {archive_id}")
        candidate = matches[0].resolve()
        if str(candidate.parent) != root_real:
            raise ValueError("package path escapes the archive root")
    if not candidate.exists():
        raise ValueError(f"archive package not found: {candidate.name}")
    return candidate


def run_job(job_id: str) -> dict[str, Any] | None:
    """Execute one queued job synchronously (also called by the daemon worker)."""
    with _JOB_LOCK:
        if job_id in _RUNNING:
            return get_job(job_id)
        _RUNNING.add(job_id)
    try:
        job = get_job(job_id)
        if job is None:
            return None
        if job.get("state") != "queued":
            return job
        action = str(job.get("action", ""))
        _update_job(job_id, state=ACTION_STATES[action], step="start", progress=1, error="")
        try:
            if action == "archive":
                _run_archive(job)
            elif action == "restore":
                _run_restore(job)
            else:
                _run_delete(job)
        except Exception as exc:
            _update_job(job_id, state="failed", step="failed", error=str(exc)[:1000])
            try:
                from modules.loop import log_tail

                log_tail.record("ERROR", "task_archive", f"job {job_id} failed: {exc}")
            except Exception:
                pass
        return get_job(job_id)
    finally:
        with _JOB_LOCK:
            _RUNNING.discard(job_id)


def _run_archive(job: dict[str, Any]) -> None:
    """Archive one task into a tar.zst package."""
    job_id = str(job["id"])
    task_id = str(job.get("task_id", "") or "")
    if not task_id:
        raise ValueError("task is required")
    _progress(job_id, "stage_files", 10)
    payload, files = _collect_payload(task_id)
    counts = dict(payload["counts"])
    _progress(job_id, "snapshot_database", 30)
    _progress(job_id, "snapshot_traffic_evidence_llm", 50)
    path = package_path(job_id, task_id)
    info = _write_package(path, payload, files)
    _progress(job_id, "compress", 85)
    _update_job(
        job_id,
        state="done",
        step="done",
        progress=100,
        archive_id=job_id,
        path=str(path),
        sha256=info["sha256"],
        original_bytes=info["original_bytes"],
        compressed_bytes=info["compressed_bytes"],
        counts=counts,
        result={"archive_id": job_id, "path": str(path), "counts": counts, **info},
    )


def _run_restore(job: dict[str, Any]) -> None:
    """Restore a package into a brand-new task."""
    job_id = str(job["id"])
    path = _resolve_job_package(job)
    _progress(job_id, "verify_package", 10)
    files, manifest = _read_package(path)
    _progress(job_id, "create_task_files", 45)
    summary = _restore_into_task(files, manifest)
    _update_job(
        job_id,
        state="done",
        step="done",
        progress=100,
        source_archive=str(job.get("source_archive", "") or manifest.get("task_id", "")),
        path=str(path),
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        result=summary,
    )


def _run_delete(job: dict[str, Any]) -> None:
    """Delete one archive package from disk."""
    job_id = str(job["id"])
    path = _resolve_job_package(job)
    _progress(job_id, "delete_package", 40)
    path.unlink(missing_ok=True)
    _update_job(job_id, state="done", step="done", progress=100, path=str(path), result={"deleted": str(path)})


def process_pending(limit: int = 10) -> list[dict[str, Any]]:
    """Run queued jobs in FIFO order (useful for tests and cron ticks)."""
    processed: list[dict[str, Any]] = []
    for job in reversed(list_jobs(limit=500)):
        if job.get("state") != "queued":
            continue
        result = run_job(str(job["id"]))
        if result is not None:
            processed.append(result)
        if len(processed) >= max(1, int(limit)):
            break
    return processed


def stats() -> dict[str, Any]:
    """Return aggregate package and job counters."""
    jobs = list(_job_doc().get("jobs", []))
    packages = list_packages()
    return {
        "jobs": len(jobs),
        "queued": sum(1 for job in jobs if job.get("state") == "queued"),
        "failed": sum(1 for job in jobs if job.get("state") == "failed"),
        "packages": len(packages),
        "bytes": sum(int(job.get("compressed_bytes", 0) or 0) for job in packages),
    }


__all__ = [
    "ARCHIVE_VERSION",
    "archive_root",
    "get_job",
    "list_jobs",
    "list_packages",
    "process_pending",
    "run_job",
    "stats",
    "submit",
    "verify_package_manifest",
    "wait_job",
]

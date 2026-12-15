"""Background memory consolidation with candidate write-back.

The Dreamer reads a bounded, sanitized window of recent activity and facts,
asks one tool-free model completion for traceable consolidation candidates,
and stores them as a review batch. Candidates never enter the planner context
or the graph until an operator approves them. Approval writes ordinary fact or
intent nodes marked ``origin: dreamer`` and keeps their citations.

Opt-in per task. A lease file serialises passes across processes, a cooldown
spaces attempts, and a per-batch cap bounds the model output.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from modules.loop import paths as loop_paths

KINDS = ("candidate_fact", "relation", "advice")
DEFAULT_MAX_RECORDS = 20
DEFAULT_MAX_CANDIDATES = 8
DEFAULT_COOLDOWN_SEC = 300
LEASE_TTL_SEC = 600
MAX_SOURCE_CHARS = 1200
MAX_TEXT_CHARS = 600
_FENCE_RE = re.compile(r"```[a-zA-Z0-9_-]*[ \t]*\n?(.*?)(?:```|\Z)", re.DOTALL)


def _path(task_id: str) -> Path:
    """Return the per-task batch store path."""
    return loop_paths.store_path(f"dreamer_{task_id}.json")


def _lease_path(task_id: str) -> Path:
    """Return the per-task lease path."""
    return loop_paths.store_path(f"dreamer_{task_id}.lock")


def _load(task_id: str) -> dict:
    """Load the batch document, tolerating missing or corrupt files."""
    try:
        data = json.loads(_path(task_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"seq": 0, "last_attempt": 0.0, "batches": []}
    if not isinstance(data, dict):
        return {"seq": 0, "last_attempt": 0.0, "batches": []}
    data.setdefault("seq", 0)
    data.setdefault("last_attempt", 0.0)
    data.setdefault("batches", [])
    return data


def _save(task_id: str, data: dict) -> None:
    """Persist the batch document atomically with private permissions."""
    path = _path(task_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    try:
        path.chmod(0o600)
    except OSError:
        pass


def enabled(task_id: str, store=None) -> bool:
    """Return whether the Dreamer is enabled for one task.

    Args:
        task_id: Task identifier.
        store: Optional task store; a task switch overrides the global knob.

    Returns:
        True when the task switch or the orchestrator setting is on.
    """
    if store is not None:
        try:
            if bool((store.get(task_id) or {}).get("dreamer")):
                return True
        except Exception:
            pass
    try:
        from modules import orchestrator_config

        return bool(orchestrator_config.loop_intel_config("dreamer").get("enabled", False))
    except Exception:
        return False


def _settings() -> dict:
    """Return the resolved Dreamer settings."""
    try:
        from modules import orchestrator_config

        return orchestrator_config.loop_intel_config("dreamer")
    except Exception:
        return {}


def _acquire_lease(task_id: str, ttl: int = LEASE_TTL_SEC) -> Path | None:
    """Acquire the cross-process Dreamer lease.

    Args:
        task_id: Task identifier.
        ttl: Seconds after which an abandoned lease is reclaimed.

    Returns:
        The lease path when acquired, else ``None``.
    """
    path = _lease_path(task_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    for _attempt in range(2):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            try:
                stale = time.time() - path.stat().st_mtime > ttl
            except OSError:
                stale = False
            if not stale:
                return None
            try:
                path.unlink()
            except OSError:
                return None
            continue
        except OSError:
            return None
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(f"{os.getpid()} {time.time():.0f}\n")
        return path
    return None


def _release_lease(path: Path | None) -> None:
    """Release a held lease file."""
    if path is None:
        return
    try:
        path.unlink()
    except OSError:
        pass


def _scrub(text: object, limit: int = MAX_SOURCE_CHARS) -> str:
    """Mask secrets and bound one source text."""
    try:
        from modules.loop.graph import scrub_secrets

        body = scrub_secrets(str(text or ""))
    except Exception:
        body = str(text or "")
    return " ".join(body.split())[:limit]


def collect_sources(graph, activity, limit: int = DEFAULT_MAX_RECORDS) -> list[dict]:
    """Collect a bounded, sanitized source window.

    Args:
        graph: Exploration graph.
        activity: Activity log.
        limit: Maximum combined records.

    Returns:
        Rows with ``kind``, ``id`` and ``text``.
    """
    cap = max(1, int(limit))
    activity_cap = max(1, cap // 2)
    fact_cap = max(1, cap - activity_cap)
    rows: list[dict] = []
    try:
        records = activity.read(activity_cap) if activity is not None else []
    except Exception:
        records = []
    for index, record in enumerate(records[-activity_cap:], start=1):
        text = _scrub(record.get("text", ""))
        if not text:
            continue
        rows.append({"kind": "activity", "id": index, "text": text})
    try:
        facts = graph.list("fact")[-fact_cap:]
    except Exception:
        facts = []
    for node in facts:
        meta = node.meta or {}
        if meta.get("cold_digest"):
            continue
        text = _scrub(node.text)
        if not text:
            continue
        rows.append({"kind": "fact", "id": int(node.node_id), "text": text})
    return rows[-cap:]


def build_prompt(task_id: str, sources: list[dict]) -> str:
    """Build the tool-free consolidation prompt.

    Args:
        task_id: Task identifier.
        sources: Sanitized source rows.

    Returns:
        Prompt text with the sources fenced as untrusted data.
    """
    from modules.loop.boundary import fence

    body = "\n".join(f"[{row['kind']}:{row['id']}] {row['text']}" for row in sources)
    return (
        "You consolidate an authorized penetration-testing campaign's memory.\n"
        "Read the bounded records below and return only JSON:\n"
        '{"candidates":[{"kind":"candidate_fact|relation|advice","text":"...",'
        '"citations":["activity:<id>","fact:<id>"]}]}\n'
        "Rules: every candidate must cite at least one record id that appears below; "
        "do not invent hosts, credentials or vulnerabilities; a candidate_fact is a durable "
        "observation, a relation links two cited facts, and advice is a suggested next direction. "
        "Return at most 8 candidates. No prose outside the JSON object.\n\n"
        f"Task: {task_id}\n" + fence("dreamer_sources", body)
    )


def _parse(reply: str, source_keys: set[str], cap: int) -> list[dict]:
    """Parse and validate candidate JSON from a completion.

    Args:
        reply: Raw model reply.
        source_keys: Allowed citation keys (``kind:id``).
        cap: Maximum candidates.

    Returns:
        Validated candidates with ``kind``, ``text`` and ``citations``.
    """
    text = str(reply or "").strip()
    fenced = _FENCE_RE.search(text)
    if fenced:
        text = fenced.group(1).strip()
    start = min((index for index in (text.find("{"), text.find("[")) if index >= 0), default=-1)
    if start < 0:
        return []
    try:
        data = json.loads(text[start:])
    except ValueError:
        return []
    raw = data.get("candidates", []) if isinstance(data, dict) else data
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind", "")).strip()
        body = " ".join(str(item.get("text", "")).split())[:MAX_TEXT_CHARS]
        if kind not in KINDS or not body:
            continue
        citations = []
        for raw_citation in item.get("citations", []) or []:
            citation = str(raw_citation).strip()
            if citation in source_keys and citation not in citations:
                citations.append(citation)
        if not citations:
            continue
        out.append({"kind": kind, "text": body, "citations": citations})
        if len(out) >= cap:
            break
    return out


def reflect(task_id: str, graph, activity, pool=None, force: bool = False, store=None) -> dict:
    """Run one Dreamer pass and store a pending candidate batch.

    Args:
        task_id: Task identifier.
        graph: Exploration graph.
        activity: Activity log.
        pool: Optional ``LlmPool``-compatible object.
        force: Ignore the cooldown and the enabled switches.
        store: Optional task store for the per-task switch.

    Returns:
        ``{"status": ..., "batch_id": ..., "candidates": ...}``; status is
        ``disabled``, ``cooldown``, ``busy``, ``no_sources``, ``unavailable``,
        ``no_candidates`` or ``pending``.
    """
    settings = _settings()
    if store is None:
        try:
            from modules.lazy_loop import TaskStore

            store = TaskStore()
        except Exception:
            store = None
    if not enabled(task_id, store) and not force:
        return {"status": "disabled", "batch_id": "", "candidates": 0}
    data = _load(task_id)
    cooldown = int(settings.get("cooldown_sec", DEFAULT_COOLDOWN_SEC) or DEFAULT_COOLDOWN_SEC)
    if not force and time.time() - float(data.get("last_attempt", 0) or 0) < cooldown:
        return {"status": "cooldown", "batch_id": "", "candidates": 0}
    lease = _acquire_lease(task_id)
    if lease is None:
        return {"status": "busy", "batch_id": "", "candidates": 0}
    try:
        sources = collect_sources(
            graph, activity, int(settings.get("max_records", DEFAULT_MAX_RECORDS) or DEFAULT_MAX_RECORDS)
        )
        if not sources:
            return {"status": "no_sources", "batch_id": "", "candidates": 0}
        if pool is None:
            from modules.lazy_loop import LlmPool

            pool = LlmPool()
        members = pool.members() or []
        if not members:
            return {"status": "unavailable", "batch_id": "", "candidates": 0}
        reply = (
            pool.complete(
                build_prompt(task_id, sources),
                max_tokens=1200,
                members=members,
                task_id=task_id,
                honor_routing=False,
            )
            or ""
        )
        source_keys = {f"{row['kind']}:{row['id']}" for row in sources}
        cap = int(settings.get("max_candidates", DEFAULT_MAX_CANDIDATES) or DEFAULT_MAX_CANDIDATES)
        candidates = _parse(reply, source_keys, cap)
        data = _load(task_id)
        data["last_attempt"] = time.time()
        if not candidates:
            _save(task_id, data)
            return {"status": "no_candidates", "batch_id": "", "candidates": 0}
        data["seq"] = int(data.get("seq", 0)) + 1
        batch = {
            "id": f"d{data['seq']:04d}",
            "created": time.time(),
            "status": "pending",
            "sources": sources,
            "candidates": candidates,
        }
        data["batches"].append(batch)
        data["batches"] = data["batches"][-50:]
        _save(task_id, data)
        return {"status": "pending", "batch_id": batch["id"], "candidates": len(candidates)}
    finally:
        _release_lease(lease)


def list_batches(task_id: str, status: str = "") -> list[dict]:
    """Return stored batches, newest first, optionally filtered by status."""
    rows = list(_load(task_id).get("batches", []))
    if status:
        rows = [row for row in rows if str(row.get("status")) == status]
    return rows[::-1]


def _batch(data: dict, batch_id: str) -> dict | None:
    """Return one batch by id."""
    for batch in data.get("batches", []):
        if str(batch.get("id")) == str(batch_id):
            return batch
    return None


def approve(task_id: str, batch_id: str, graph, activity, candidate_ids=None) -> dict:
    """Write back approved candidates as graph nodes.

    Args:
        task_id: Task identifier.
        batch_id: Batch to approve.
        graph: Exploration graph.
        activity: Activity log.
        candidate_ids: Optional subset of candidate indexes.

    Returns:
        ``{"status": ..., "written": [...]}``; status is ``unknown``,
        ``already`` or ``approved``.
    """
    data = _load(task_id)
    batch = _batch(data, batch_id)
    if batch is None:
        return {"status": "unknown", "written": []}
    if str(batch.get("status")) != "pending":
        return {"status": "already", "written": []}
    wanted = {int(item) for item in candidate_ids or []}
    written: list[int] = []
    for index, candidate in enumerate(batch.get("candidates", [])):
        if wanted and index not in wanted:
            continue
        kind = str(candidate.get("kind"))
        text = str(candidate.get("text", ""))[:MAX_TEXT_CHARS]
        citations = [str(item) for item in candidate.get("citations", [])]
        meta = {
            "origin": "dreamer",
            "confidence": "inferred",
            "source": "dreamer",
            "provenance": "inference",
            "verification": "unverified",
            "citations": citations,
            "dreamer_batch": str(batch_id),
        }
        if kind == "advice":
            node = graph.add_node("intent", text, priority=5, meta={**meta, "state": "planner_advice"})
        else:
            if kind == "relation":
                meta["relation"] = True
            node = graph.add_node("fact", text, state="done", meta=meta)
        written.append(node.node_id)
        activity.emit("dreamer", "write-back", f"#{node.node_id} {kind}: {text[:160]}", intent_id=node.node_id)
    batch["status"] = "approved"
    batch["approved_at"] = time.time()
    batch["written"] = written
    _save(task_id, data)
    return {"status": "approved", "written": written}


def reject(task_id: str, batch_id: str) -> dict:
    """Reject one pending batch without writing anything."""
    data = _load(task_id)
    batch = _batch(data, batch_id)
    if batch is None:
        return {"status": "unknown"}
    if str(batch.get("status")) != "pending":
        return {"status": "already"}
    batch["status"] = "rejected"
    batch["rejected_at"] = time.time()
    _save(task_id, data)
    return {"status": "rejected"}

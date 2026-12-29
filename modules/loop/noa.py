"""Model-driven context takeover and restore for loop agents.

NoA archives the full raw context before compressing it, so a compacted
conversation can always be restored or audited. Compression asks the active
LLM pool for a dense summary and falls back to a deterministic extractive
summary when no model is available. The feature is opt-in; when disabled
callers keep their original context untouched.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Any

from core.atomic_store import update_json, write_bytes_atomic
from modules.loop.paths import load_json, save_json, store_path

DEFAULT_MAX_CHARS = 12000
DEFAULT_KEEP_RECENT = 6
DEFAULT_SUMMARY_CHARS = 1200
ARCHIVE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_SECRET_RE = re.compile(
    r"(?i)((?:token|secret|password|passwd|api[_-]?key|authorization)\s*[=:]\s*)([^\s,;]+)"
)
_LOCK = threading.Lock()


def _now() -> float:
    """Return current epoch seconds."""
    return time.time()


def _redact(text: str) -> str:
    """Mask obvious secret assignments before archiving or summarizing."""
    return _SECRET_RE.sub(r"\1[REDACTED]", str(text or ""))


def _settings_path() -> Path:
    """Resolve persisted runtime overrides for NoA."""
    return store_path("noa_settings.json")


def config() -> dict[str, Any]:
    """Resolve NoA settings: defaults < YAML profile < payload < API override."""
    settings: dict[str, Any] = {
        "enabled": False,
        "max_chars": DEFAULT_MAX_CHARS,
        "keep_recent": DEFAULT_KEEP_RECENT,
        "summary_chars": DEFAULT_SUMMARY_CHARS,
    }
    try:
        from modules import orchestrator_config

        profile = orchestrator_config.profile_config().get("noa") or {}
        if isinstance(profile, dict):
            for key in ("enabled", "max_chars", "keep_recent", "summary_chars"):
                if key in profile:
                    settings[key] = profile[key]
    except Exception:
        pass
    try:
        from core.config import load_payload

        payload = load_payload() or {}
        section = ((payload.get("orchestrator") or {}).get("noa")) or {}
        if isinstance(section, dict):
            for key in ("enabled", "max_chars", "keep_recent", "summary_chars"):
                if key in section:
                    settings[key] = section[key]
        if "noa_compaction" in payload:
            settings["enabled"] = bool(payload.get("noa_compaction"))
    except Exception:
        pass
    override = load_json(_settings_path(), {})
    if isinstance(override, dict):
        for key in ("enabled", "max_chars", "keep_recent", "summary_chars"):
            if key in override:
                settings[key] = override[key]
    settings["enabled"] = bool(settings.get("enabled", False))
    settings["max_chars"] = max(500, min(200000, int(settings.get("max_chars", DEFAULT_MAX_CHARS) or DEFAULT_MAX_CHARS)))
    settings["keep_recent"] = max(1, min(40, int(settings.get("keep_recent", DEFAULT_KEEP_RECENT) or DEFAULT_KEEP_RECENT)))
    settings["summary_chars"] = max(200, min(8000, int(settings.get("summary_chars", DEFAULT_SUMMARY_CHARS) or DEFAULT_SUMMARY_CHARS)))
    return settings


def enabled() -> bool:
    """Return whether NoA context takeover is enabled."""
    return bool(config().get("enabled"))


def set_settings(updates: dict[str, Any]) -> dict[str, Any]:
    """Persist operator overrides for the NoA switches."""
    current = load_json(_settings_path(), {})
    if not isinstance(current, dict):
        current = {}
    for key in ("enabled", "max_chars", "keep_recent", "summary_chars"):
        if key in (updates or {}):
            current[key] = updates[key]
    save_json(_settings_path(), current)
    return config()


def _task_slug(task_id: str) -> str:
    """Return a safe task identifier for the archive directory."""
    clean = re.sub(r"[^A-Za-z0-9_.-]", "_", str(task_id or "shared"))[:80]
    return clean or "shared"


def _archive_dir(task_id: str) -> Path:
    """Return the per-task NoA archive directory, creating it lazily."""
    path = store_path(f"noa_{_task_slug(task_id)}")
    return path


def _index_path(task_id: str) -> Path:
    """Return the per-task archive index path."""
    return store_path(f"noa_{_task_slug(task_id)}_index.json")


def _canonical(value: Any) -> str:
    """Return stable JSON text for hashing."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _archive_file(task_id: str, archive_id: str) -> Path:
    """Resolve one archive file under the task directory."""
    if not ARCHIVE_ID_RE.match(str(archive_id or "")):
        raise ValueError("invalid archive id")
    return _archive_dir(task_id) / f"archive_{archive_id}.json"


def _next_id(task_id: str) -> str:
    """Allocate the next archive id atomically in the task index."""
    box = {"seq": 0}

    def _mutate(payload: dict) -> None:
        seq = int(payload.get("seq", 0) or 0) + 1
        payload["seq"] = seq
        box["seq"] = seq

    update_json(_index_path(task_id), _mutate, {"seq": 0})
    return f"n{box['seq']:06d}"


def archive_messages(
    task_id: str,
    messages: list[dict],
    session_id: str = "agent",
    kind: str = "messages",
    summary: str = "",
    model: str = "",
    meta: dict | None = None,
) -> dict[str, Any]:
    """Persist raw messages before compaction and return archive metadata."""
    rows = [dict(item) for item in (messages or []) if isinstance(item, dict)]
    raw_text = _canonical(rows)
    archive_id = _next_id(task_id)
    directory = _archive_dir(task_id)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    record = {
        "id": archive_id,
        "task_id": str(task_id or ""),
        "session_id": str(session_id or "agent")[:120],
        "kind": str(kind or "messages")[:40],
        "ts": _now(),
        "model": str(model or "")[:120],
        "sha256": hashlib.sha256(raw_text.encode("utf-8")).hexdigest(),
        "chars": len(raw_text),
        "count": len(rows),
        "summary": _redact(summary)[:8000],
        "meta": dict(meta or {}),
        "messages": rows,
    }
    target = _archive_file(task_id, archive_id)
    write_bytes_atomic(target, json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8"))
    try:
        target.chmod(0o600)
    except OSError:
        pass
    return {key: value for key, value in record.items() if key != "messages"}


def archive_text(
    task_id: str,
    text: str,
    session_id: str = "agent",
    kind: str = "text",
    summary: str = "",
    model: str = "",
    meta: dict | None = None,
) -> dict[str, Any]:
    """Persist raw text before compression and return archive metadata."""
    body = str(text or "")
    archive_id = _next_id(task_id)
    directory = _archive_dir(task_id)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    record = {
        "id": archive_id,
        "task_id": str(task_id or ""),
        "session_id": str(session_id or "agent")[:120],
        "kind": str(kind or "text")[:40],
        "ts": _now(),
        "model": str(model or "")[:120],
        "sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
        "chars": len(body),
        "count": 1,
        "summary": _redact(summary)[:8000],
        "meta": dict(meta or {}),
        "text": body,
    }
    target = _archive_file(task_id, archive_id)
    write_bytes_atomic(target, json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8"))
    try:
        target.chmod(0o600)
    except OSError:
        pass
    return {key: value for key, value in record.items() if key not in ("text", "messages")}


def _legacy_digests(task_id: str) -> list[dict[str, Any]]:
    """List legacy cold-compactor digest archives in the same directory."""
    directory = _archive_dir(task_id)
    out: list[dict[str, Any]] = []
    try:
        paths = sorted(directory.glob("digest_*.json"), key=lambda item: item.stat().st_mtime, reverse=True)[:100]
    except OSError:
        return []
    for path in paths:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append(
            {
                "id": path.stem,
                "task_id": str(task_id or ""),
                "session_id": "cold_compactor",
                "kind": "digest",
                "ts": float(payload.get("ts", 0.0) or 0.0),
                "model": "",
                "sha256": hashlib.sha256(_canonical(payload).encode()).hexdigest(),
                "chars": len(_canonical(payload)),
                "count": len(payload.get("members", []) or []),
                "summary": str(payload.get("signature", ""))[:120],
                "legacy": True,
            }
        )
    return out


def list_archives(task_id: str, limit: int = 100) -> list[dict[str, Any]]:
    """List NoA archives for one task, newest first."""
    directory = _archive_dir(task_id)
    out: list[dict[str, Any]] = []
    try:
        paths = list(directory.glob("archive_*.json"))
    except OSError:
        paths = []
    for path in paths:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append(
            {
                "id": str(payload.get("id", path.stem.replace("archive_", ""))),
                "task_id": str(payload.get("task_id", task_id)),
                "session_id": str(payload.get("session_id", "")),
                "kind": str(payload.get("kind", "messages")),
                "ts": float(payload.get("ts", 0.0) or 0.0),
                "model": str(payload.get("model", "")),
                "sha256": str(payload.get("sha256", "")),
                "chars": int(payload.get("chars", 0) or 0),
                "count": int(payload.get("count", 0) or 0),
                "summary": str(payload.get("summary", "")),
                "legacy": False,
            }
        )
    out.extend(_legacy_digests(task_id))
    out.sort(key=lambda row: (float(row.get("ts", 0.0) or 0.0), str(row.get("id", ""))), reverse=True)
    return out[: max(1, min(1000, int(limit or 100)))]


def get_archive(task_id: str, archive_id: str) -> dict[str, Any]:
    """Return one full archive record with raw messages/text."""
    clean = str(archive_id or "").strip()
    if clean.startswith("digest_"):
        directory = _archive_dir(task_id)
        if not ARCHIVE_ID_RE.match(clean):
            raise ValueError("invalid archive id")
        # codeql[py/path-injection] clean matches ARCHIVE_ID_RE and directory is the store-confined task dir
        path = directory / f"{clean}.json"
        # codeql[py/path-injection] path is confined under the store directory
        if not path.exists():
            raise KeyError(f"unknown archive: {archive_id}")
        # codeql[py/path-injection] path is confined under the store directory
        payload = json.loads(path.read_text(encoding="utf-8"))
        return {
            "id": clean,
            "task_id": str(task_id or ""),
            "kind": "digest",
            "legacy": True,
            "members": payload.get("members", []),
            "anchors": payload.get("anchors", []),
            "summary": str(payload.get("signature", "")),
            "ts": float(payload.get("ts", 0.0) or 0.0),
        }
    # codeql[py/path-injection] _archive_file validates archive_id and confines the path under the store dir
    path = _archive_file(task_id, clean)
    # codeql[py/path-injection] path is confined under the store directory
    if not path.exists():
        raise KeyError(f"unknown archive: {archive_id}")
    # codeql[py/path-injection] path is confined under the store directory
    return json.loads(path.read_text(encoding="utf-8"))


def verify_archive(task_id: str, archive_id: str) -> dict[str, Any]:
    """Recompute the raw archive checksum and compare it with the record."""
    record = get_archive(task_id, archive_id)
    if record.get("legacy"):
        return {"id": archive_id, "ok": True, "legacy": True}
    body = record.get("messages") if record.get("messages") is not None else record.get("text", "")
    actual = hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()
    if "messages" not in record:
        actual = hashlib.sha256(str(body or "").encode("utf-8")).hexdigest()
    return {"id": archive_id, "ok": actual == record.get("sha256"), "expected": record.get("sha256"), "actual": actual}


def restore(task_id: str, archive_id: str, target: str = "", intent_id: int = 0) -> dict[str, Any]:
    """Restore one archive into the conversation store.

    Args:
        task_id: Task owning the archive.
        archive_id: Archive identifier from :func:`list_archives`.
        target: ``conversation`` writes the messages back into the stored
            intent/session; empty only returns the archive.
        intent_id: Intent id when restoring one intent conversation.

    Returns:
        Dict with the archive and whether messages were written.
    """
    record = get_archive(task_id, archive_id)
    written = False
    messages = list(record.get("messages", []) or [])
    if target == "conversation" and messages:
        from modules.lazy_agent import ConversationStore

        store = ConversationStore(task_id)
        session_id = str(record.get("session_id", "agent") or "agent")
        if session_id.startswith("intent_") and not intent_id:
            try:
                intent_id = int(session_id.split("_", 1)[1])
            except ValueError:
                intent_id = 0
        if intent_id:
            store.save_intent(intent_id, messages)
        else:
            store.save_session(session_id if session_id != "agent" else "main", messages)
        written = True
    return {"archive": record, "restored": written, "messages": len(messages) if written else 0}


def _messages_text(messages: list[dict]) -> str:
    """Flatten conversation messages into a bounded transcript."""
    lines: list[str] = []
    for message in messages:
        role = str(message.get("role", "?"))
        content = message.get("content", "")
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False, default=str)
        tool_calls = message.get("tool_calls")
        if tool_calls:
            content = f"{content} tool_calls={json.dumps(tool_calls, ensure_ascii=False, default=str)}"
        lines.append(f"{role}: {content}")
    return _redact("\n".join(lines))


def deterministic_summary(text: str, limit: int = DEFAULT_SUMMARY_CHARS) -> str:
    """Build a deterministic extractive summary when no model answers."""
    body = _redact(text or "")
    lines = [re.sub(r"\s+", " ", line).strip() for line in body.splitlines() if line.strip()]
    if not lines:
        return "(empty context)"
    important = [
        line
        for line in lines
        if re.search(r"(?i)(error|result|found|port|host|credential|password|finding|vuln|cve|http|denied|success)", line)
    ]
    picked: list[str] = []
    for line in [*(important[:24]), *lines[:12], *lines[-12:]]:
        if line not in picked:
            picked.append(line)
        if len("\n".join(picked)) >= limit:
            break
    summary = "\n".join(picked)[:limit]
    return f"(deterministic summary of {len(lines)} lines)\n{summary}"


def _model_summary(task_id: str, text: str, limit: int, pool=None, session_id: str = "") -> tuple[str, str]:
    """Ask the pool for a dense summary; return (summary, model_name)."""
    try:
        if pool is None:
            from modules.lazy_loop import LlmPool

            pool = LlmPool()
        members = pool.members() if hasattr(pool, "members") else []
        if not members:
            return deterministic_summary(text, limit), ""
        prompt = (
            "Compress this agent context into a dense handoff summary. Keep hosts, ports, "
            "credentials, commands, findings, open threads and constraints; drop repetition. "
            f"Reply in plain text, at most {max(200, int(limit))} characters.\n\nContext:\n{text[:60000]}"
        )
        reply = pool.complete(prompt, max_tokens=max(256, int(limit // 3)), task_id=task_id) or ""
        reply = str(reply).strip()
        if reply:
            return _redact(reply)[:limit], "llm"
    except Exception:
        pass
    return deterministic_summary(text, limit), ""


def compress_messages(
    task_id: str,
    messages: list[dict],
    session_id: str = "agent",
    budget: int = 0,
    keep_recent: int = 0,
    pool=None,
) -> dict[str, Any]:
    """Archive raw messages and replace the older prefix with a summary.

    Returns:
        Dict with ``compacted``, ``messages``, ``archive`` and ``summary``.
    """
    rows = [dict(item) for item in (messages or []) if isinstance(item, dict)]
    settings = config()
    limit = int(budget or settings["max_chars"])
    keep = int(keep_recent or settings["keep_recent"])
    system: list[dict] = []
    body = rows
    if rows and str(rows[0].get("role", "")) == "system":
        system = [rows[0]]
        body = rows[1:]
    raw_chars = len(_canonical(rows))
    if not enabled() or raw_chars <= limit or len(body) <= keep:
        return {"compacted": False, "messages": rows, "archive": None, "summary": "", "chars": raw_chars}
    older = body[:-keep] if keep else body
    recent = body[-keep:] if keep else []
    transcript = _messages_text(older)
    summary, model = _model_summary(task_id, transcript, settings["summary_chars"], pool=pool, session_id=session_id)
    archive = archive_messages(
        task_id,
        rows,
        session_id=session_id,
        kind="messages",
        summary=summary,
        model=model,
        meta={"kept_recent": len(recent), "older": len(older), "reason": "context_budget"},
    )
    header = (
        f"[NOA context archived id={archive['id']} sha256={archive['sha256'][:12]} "
        f"messages={len(rows)} kept_recent={len(recent)}]\n{summary}"
    )
    compacted = [*system, {"role": "system", "content": header}, *recent]
    return {
        "compacted": True,
        "messages": compacted,
        "archive": archive,
        "summary": summary,
        "chars": len(_canonical(compacted)),
    }


def compress_text(
    task_id: str,
    text: str,
    session_id: str = "agent",
    kind: str = "text",
    limit: int = 0,
    pool=None,
) -> dict[str, Any]:
    """Archive raw text and return its summary plus archive metadata."""
    settings = config()
    cap = int(limit or settings["summary_chars"])
    summary, model = _model_summary(task_id, _redact(text), cap, pool=pool, session_id=session_id)
    archive = archive_text(
        task_id,
        text,
        session_id=session_id,
        kind=kind,
        summary=summary,
        model=model,
        meta={"reason": "manual_compress"},
    )
    return {"id": archive["id"], "summary": summary, "archive": archive, "chars": int(archive.get("chars", 0))}


def context_block(task_id: str, limit: int = 3, chars: int = 1200) -> str:
    """Render recent NOA archive summaries for prompt injection."""
    try:
        if not enabled():
            return ""
        rows = [row for row in list_archives(task_id, limit=limit * 2) if row.get("summary") and not row.get("legacy")]
        rows = rows[: max(1, limit)]
        if not rows:
            return ""
        lines = [
            f"- {row['id']} [{row.get('kind', '')}] {str(row.get('summary', ''))[:max(80, chars // max(1, limit))]}"
            for row in rows
        ]
        return "Compressed context archives (restore via noa_restore):\n" + "\n".join(lines)
    except Exception:
        return ""


def stats(task_id: str) -> dict[str, Any]:
    """Return archive counters for the task."""
    rows = list_archives(task_id, limit=1000)
    return {
        "archives": len(rows),
        "characters": sum(int(row.get("chars", 0) or 0) for row in rows),
        "last_ts": max((float(row.get("ts", 0.0) or 0.0) for row in rows), default=0.0),
        "enabled": enabled(),
    }


def noa_tools() -> list[dict[str, Any]]:
    """Return tool specs (name, summary) for the loop tool registry."""
    return [
        {"name": "noa_compress", "description": "Archive and compress one text block or conversation."},
        {"name": "noa_restore", "description": "List or restore a NoA context archive."},
    ]


__all__ = [
    "DEFAULT_KEEP_RECENT",
    "DEFAULT_MAX_CHARS",
    "archive_messages",
    "archive_text",
    "compress_messages",
    "compress_text",
    "config",
    "context_block",
    "deterministic_summary",
    "enabled",
    "get_archive",
    "list_archives",
    "restore",
    "set_settings",
    "stats",
    "verify_archive",
]

"""Conversation and side-question operator administration.

Conversations map one task-chat session to a stable ``task:session`` id so
the global conversation API, message detail and batch delete share the
existing ``TaskChat`` persistence. Side questions add a request lifecycle
around the synchronous ``SideQuestions`` store so the UI can stream events
or cancel an in-flight question without inventing a second transcript.
"""

from __future__ import annotations

import re
import threading
import time
import uuid

from modules.loop.paths import load_json, save_json, store_path

MAX_QUESTION = 4000
MAX_MESSAGE = 4000
MAX_SESSION = 80
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_SIDE_LOCK = threading.Lock()


def _chat():
    """Return a fresh TaskChat store."""
    from modules.lazy_loop import TaskChat

    return TaskChat()


def _store():
    """Return a fresh task store."""
    from modules.lazy_loop import TaskStore

    return TaskStore()


def _side():
    """Return a fresh SideQuestions store."""
    from modules.lazy_loop import SideQuestions

    return SideQuestions()


def _now() -> float:
    """Return current epoch seconds."""
    return time.time()


def _parse_conversation_id(raw: str) -> tuple[str, str]:
    """Split a ``task:session`` conversation id; bare ids default to main."""
    text = str(raw or "").strip()
    if ":" in text:
        task_id, session = text.split(":", 1)
        return task_id.strip(), (session.strip() or "main")[:MAX_SESSION]
    return text, "main"


def _require_task(task_id: str) -> dict:
    """Return the task record or raise KeyError."""
    record = _store().get(str(task_id or ""))
    if record is None:
        raise KeyError("task not found")
    return record


def _conversation_id(task_id: str, session: str) -> str:
    """Return the stable external id for one task-chat session."""
    return f"{task_id}:{session}"


def _conversation_row(task_id: str, row: dict, status: str = "idle") -> dict:
    """Serialize one task-chat session as a conversation."""
    session = str(row.get("session", "main") or "main")
    return {
        "id": _conversation_id(task_id, session),
        "conversation_id": _conversation_id(task_id, session),
        "task_id": task_id,
        "session": session,
        "title": str(row.get("title") or session),
        "pinned": bool(row.get("pinned")),
        "turns": int(row.get("turns", 0) or 0),
        "last_ts": float(row.get("last_ts", 0.0) or 0.0),
        "status": status,
        "profile": str(row.get("profile", "") or ""),
    }


def list_conversations(task_id: str = "", limit: int = 200) -> list[dict]:
    """Return conversations across tasks or for one task."""
    chat = _chat()
    if task_id:
        _require_task(task_id)
        task_ids = [task_id]
    else:
        task_ids = [str(r.get("task_id", "")) for r in _store().list() if r.get("task_id")]
    rows: list[dict] = []
    for current in task_ids:
        for row in chat.conversations(current):
            rows.append(_conversation_row(current, row))
    rows.sort(key=lambda r: (not r["pinned"], -float(r["last_ts"] or 0.0), r["id"]))
    return rows[: max(1, int(limit or 200))]


def create_conversation(task_id: str, session: str = "", title: str = "") -> dict:
    """Create (or ensure) one task-chat conversation session."""
    _require_task(task_id)
    name = str(session or f"session-{uuid.uuid4().hex[:8]}").strip()[:MAX_SESSION] or "main"
    chat = _chat()
    chat.update_conversation(task_id, name, title=str(title or name)[:120], pinned=False)
    row = next((r for r in chat.conversations(task_id) if r["session"] == name), {"session": name, "title": title or name, "pinned": False, "turns": 0, "last_ts": 0.0})
    return _conversation_row(task_id, row)


def get_conversation(conversation_id: str) -> dict:
    """Return one conversation by ``task:session`` id."""
    task_id, session = _parse_conversation_id(conversation_id)
    _require_task(task_id)
    row = next((r for r in _chat().conversations(task_id) if r["session"] == session), None)
    if row is None:
        raise KeyError("conversation not found")
    return _conversation_row(task_id, row)


def rename_conversation(conversation_id: str, title: str) -> dict:
    """Rename one conversation (task-chat session)."""
    task_id, session = _parse_conversation_id(conversation_id)
    _require_task(task_id)
    chat = _chat()
    row = chat.update_conversation(task_id, session, title=str(title or ""))
    return _conversation_row(task_id, {**{"turns": 0, "last_ts": 0.0}, **row})


def update_conversation(conversation_id: str, body: dict) -> dict:
    """Update conversation title and/or pinned/profile fields."""
    task_id, session = _parse_conversation_id(conversation_id)
    _require_task(task_id)
    if not isinstance(body, dict):
        raise ValueError("invalid JSON")
    if "title" not in body and "pinned" not in body and "profile" not in body:
        raise ValueError("no editable fields supplied")
    chat = _chat()
    kwargs: dict = {}
    if "pinned" in body:
        kwargs["pinned"] = bool(body.get("pinned"))
    if "title" in body:
        kwargs["title"] = str(body.get("title") or "")
    row = chat.update_conversation(task_id, session, **kwargs)
    if "profile" in body:
        meta = chat._meta(task_id)
        info = dict(meta["sessions"].get(session) or {})
        info["profile"] = str(body.get("profile") or "")[:120]
        meta["sessions"][session] = info
        chat._save_meta(task_id, meta)
        row["profile"] = info["profile"]
    full = next((r for r in chat.conversations(task_id) if r["session"] == session), {"session": session, "title": row.get("title", session), "pinned": row.get("pinned", False), "turns": 0, "last_ts": 0.0})
    full.setdefault("profile", row.get("profile", ""))
    return _conversation_row(task_id, full)


def delete_conversation(conversation_id: str) -> bool:
    """Delete one conversation's turns and metadata."""
    task_id, session = _parse_conversation_id(conversation_id)
    _require_task(task_id)
    return _chat().remove(task_id, session)


def delete_conversations_batch(ids: list) -> dict:
    """Delete several conversations, reporting per-id results."""
    if not isinstance(ids, list) or not ids:
        raise ValueError("ids must be a non-empty list")
    results = []
    for raw in ids[:200]:
        conv_id = str(raw or "").strip()
        try:
            deleted = delete_conversation(conv_id)
            results.append({"id": conv_id, "deleted": bool(deleted)})
        except KeyError:
            results.append({"id": conv_id, "deleted": False, "error": "conversation not found"})
        except Exception as exc:
            results.append({"id": conv_id, "deleted": False, "error": str(exc)[:160]})
    return {"results": results, "deleted": sum(1 for r in results if r.get("deleted"))}


def conversation_messages(conversation_id: str, limit: int = 100) -> list[dict]:
    """Return numbered messages for one conversation."""
    task_id, session = _parse_conversation_id(conversation_id)
    _require_task(task_id)
    turns = _chat().log(task_id, max(1, int(limit or 100)), session=session)
    return [
        {
            "seq": index + 1,
            "role": str(turn.get("role", "")),
            "text": str(turn.get("text", "")),
            "ts": float(turn.get("ts", 0.0) or 0.0),
            "session": session,
        }
        for index, turn in enumerate(turns)
    ]


def conversation_message(conversation_id: str, seq: int) -> dict:
    """Return one message by sequence number (1-based)."""
    messages = conversation_messages(conversation_id)
    if int(seq) <= 0 or int(seq) > len(messages):
        raise KeyError("message not found")
    return messages[int(seq) - 1]


def send_conversation_message(conversation_id: str, message: str, pool=None) -> dict:
    """Append one human message and produce a task-context answer."""
    task_id, session = _parse_conversation_id(conversation_id)
    _require_task(task_id)
    text = str(message or "").strip()
    if not text:
        raise ValueError("message is required")
    if len(text) > MAX_MESSAGE:
        raise ValueError(f"message must be at most {MAX_MESSAGE} characters")
    from modules import lazy_mentions

    result = _chat().say(task_id, lazy_mentions.compose_message(text), pool=pool, session=session)
    return {"conversation_id": conversation_id, "task_id": task_id, "session": session, "turn": result}


def stop_conversation(conversation_id: str) -> dict:
    """Best-effort stop acknowledgement for one conversation."""
    task_id, session = _parse_conversation_id(conversation_id)
    _require_task(task_id)
    return {"conversation_id": conversation_id, "stopped": True, "session": session}


def task_chat_status(task_id: str) -> dict:
    """Return whether a task chat is busy (synchronous chats are idle)."""
    _require_task(task_id)
    return {"task_id": task_id, "busy": False, "status": "idle"}


def stop_task_chat(task_id: str) -> dict:
    """Acknowledge stopping the task main chat."""
    _require_task(task_id)
    return {"task_id": task_id, "stopped": True}


def _side_requests_path():
    """Return the persisted side-question request store path."""
    return store_path("side_requests.json")


def _load_requests() -> dict:
    """Load the side-question request ledger."""
    raw = load_json(_side_requests_path(), {"seq": 0, "items": []})
    return {"seq": int(raw.get("seq", 0) or 0), "items": list(raw.get("items", []) or [])}


def _save_requests(payload: dict) -> None:
    """Persist the side-question request ledger under lock."""
    save_json(_side_requests_path(), payload)


def _validate_request_id(request_id: str) -> str:
    """Validate a caller-supplied request id or mint one."""
    text = str(request_id or "").strip()
    if not text:
        return uuid.uuid4().hex
    if not REQUEST_ID_RE.match(text):
        raise ValueError("request_id must be 1..128 chars of letters, digits, - _ . :")
    return text


def _side_record(row: dict) -> dict:
    """Serialize one side-question request for the API."""
    return {
        "id": row.get("id", ""),
        "request_id": row.get("request_id", row.get("id", "")),
        "task_id": str(row.get("task_id", "")),
        "session": str(row.get("session", "btw")),
        "intent_id": int(row.get("intent_id", 0) or 0),
        "question": str(row.get("question", "")),
        "answer": str(row.get("answer", "")),
        "status": str(row.get("status", "pending")),
        "error": str(row.get("error", "")),
        "budget": int(row.get("budget", 0) or 0),
        "created": float(row.get("created", 0.0) or 0.0),
        "updated": float(row.get("updated", 0.0) or 0.0),
    }


def _update_request(request_id: str, **fields) -> dict | None:
    """Update one side-question request and return it."""
    with _SIDE_LOCK:
        payload = _load_requests()
        updated = None
        for row in payload["items"]:
            if str(row.get("id", "")) == str(request_id):
                row.update(fields)
                row["updated"] = _now()
                updated = dict(row)
                break
        if updated is not None:
            _save_requests(payload)
        return updated


def _find_request(request_id: str) -> dict | None:
    """Find one request by id."""
    for row in _load_requests()["items"]:
        if str(row.get("id", "")) == str(request_id) or str(row.get("request_id", "")) == str(request_id):
            return dict(row)
    return None


def _run_side_request(request_id: str, task_id: str, question: str, session: str, use_llm: bool) -> dict:
    """Answer one side question through SideQuestions and settle its record."""
    pool = None
    if use_llm:
        try:
            from modules.lazy_loop import LlmPool

            pool = LlmPool()
        except Exception:
            pool = None
    try:
        result = _side().ask(task_id, question, pool=pool, session=session)
        record = _update_request(
            request_id,
            status="answered",
            answer=str(result.get("answer", "")),
            budget=int(result.get("budget", 0) or 0),
            side_id=result.get("id", 0),
        )
        return _side_record(record or {})
    except Exception as exc:
        record = _update_request(request_id, status="error", error=str(exc)[:300])
        return _side_record(record or {})


def ask_side_question(
    task_id: str,
    question: str,
    *,
    session: str = "btw",
    intent_id: int = 0,
    request_id: str = "",
    use_llm: bool = False,
    background: bool = False,
) -> dict:
    """Create and run one side-question request.

    With ``background=True`` the answer runs on a daemon thread and the
    caller receives a ``pending`` record; otherwise the answer comes back
    in the same response. Reusing a request id for a different question is
    rejected so retries stay idempotent.
    """
    _require_task(task_id)
    clean = str(question or "").strip()
    if not clean or len(clean) > MAX_QUESTION:
        raise ValueError("question must be 1..4000 characters")
    clean_session = str(session or "btw").strip()[:MAX_SESSION] or "btw"
    rid = _validate_request_id(request_id)
    existing = _find_request(rid)
    if existing is not None:
        if str(existing.get("question", "")) != clean:
            raise ValueError("request_id already used for a different question")
        return _side_record(existing)
    with _SIDE_LOCK:
        payload = _load_requests()
        payload["seq"] = int(payload.get("seq", 0) or 0) + 1
        row = {
            "id": rid,
            "request_id": rid,
            "seq": payload["seq"],
            "task_id": task_id,
            "session": clean_session,
            "intent_id": int(intent_id or 0),
            "question": clean,
            "answer": "",
            "status": "pending",
            "error": "",
            "budget": 0,
            "created": _now(),
            "updated": _now(),
        }
        payload["items"].append(row)
        _save_requests(payload)
    if background:
        threading.Thread(
            target=_run_side_request,
            args=(rid, task_id, clean, clean_session, bool(use_llm)),
            daemon=True,
            name=f"side-question-{rid[:12]}",
        ).start()
        return _side_record(row)
    return _run_side_request(rid, task_id, clean, clean_session, bool(use_llm))


def side_question_events(request_id: str) -> list[dict]:
    """Return the current event snapshot for one side-question request."""
    try:
        record = _find_request(request_id)
    except Exception:
        record = None
    if record is None:
        raise KeyError("side question request not found")
    public = _side_record(record)
    events = [{"event": "state", "data": public}]
    if public["status"] in ("answered", "error", "cancelled"):
        events.append({"event": "done", "data": {"status": public["status"]}})
    return events


def cancel_side_question(request_id: str) -> dict:
    """Cancel a pending side-question request (answered rows stay intact)."""
    record = _find_request(request_id)
    if record is None:
        raise KeyError("side question request not found")
    if str(record.get("status")) not in ("pending",):
        return _side_record(record) | {"cancelled": False}
    updated = _update_request(request_id, status="cancelled", answer="", error="cancelled by operator")
    return _side_record(updated or {}) | {"cancelled": True}


def side_question_history(task_id: str, session: str = "", limit: int = 100) -> list[dict]:
    """Return stored side-question history merging requests and legacy items."""
    records = [_side_record(row) for row in _load_requests()["items"] if str(row.get("task_id", "")) == task_id]
    if session:
        records = [r for r in records if r["session"] == session]
    known = {r["request_id"] for r in records}
    for item in _side().history(task_id, session=session, limit=limit):
        key = f"legacy:{item.get('id', '')}"
        if key in known:
            continue
        records.append(
            {
                "id": key,
                "request_id": key,
                "task_id": task_id,
                "session": str(item.get("session", "btw") or "btw"),
                "intent_id": 0,
                "question": str(item.get("question", "")),
                "answer": str(item.get("answer", "")),
                "status": "answered",
                "error": "",
                "budget": int(item.get("budget", 0) or 0),
                "created": float(item.get("ts", 0.0) or 0.0),
                "updated": float(item.get("ts", 0.0) or 0.0),
            }
        )
    records.sort(key=lambda r: -float(r.get("created", 0.0) or 0.0))
    return records[: max(1, int(limit or 100))]


__all__ = [
    "MAX_QUESTION",
    "REQUEST_ID_RE",
    "ask_side_question",
    "cancel_side_question",
    "conversation_message",
    "conversation_messages",
    "create_conversation",
    "delete_conversation",
    "delete_conversations_batch",
    "get_conversation",
    "list_conversations",
    "rename_conversation",
    "send_conversation_message",
    "side_question_events",
    "side_question_history",
    "stop_conversation",
    "stop_task_chat",
    "task_chat_status",
    "update_conversation",
]

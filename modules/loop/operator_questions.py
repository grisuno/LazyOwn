"""Operator questions asked by a worker, and the answer flow that resumes it.

A worker that cannot proceed alone (CAPTCHA, OTP, 2FA, a decision, a browser
step only a human can complete) records one question and stops its intent. The
intent settles as ``blocked``; the answer reopens it, attaches the answer as an
operator steer message and wakes the task so the next round claims it again.

When the question names a URL, the answer flow reuses the browser identity sync:
the operator completes the step in their own browser with the sync extension,
and the C2/proxy reuses those cookies. Only the cookie count is reported; no
cookie value ever reaches the question, the answer or the prompt.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

from core.atomic_store import update_json
from modules.loop.paths import load_json, now_epoch, store_path

QUESTIONS_FILE = "operator_questions.json"
MAX_QUESTION_CHARS = 2000
MAX_ANSWER_CHARS = 4000
STATUSES = ("pending", "answered", "expired", "cancelled")
DEFAULT_TIMEOUT_SEC = 900


def _host(url: str) -> str:
    """Return the lowercased hostname of a URL, or an empty string."""
    try:
        return str(urlparse(str(url or "")).hostname or "").strip().lower()
    except ValueError:
        return ""


class OperatorQuestionStore:
    """Cross-process store for worker questions and their answers."""

    def __init__(self, path: Path | None = None) -> None:
        """Bind the store file."""
        self._path = Path(path) if path is not None else store_path(QUESTIONS_FILE)

    def _read(self) -> dict:
        """Return the persisted document."""
        return load_json(self._path, {"seq": 0, "items": {}})

    def create(self, task_id: str, intent_id: int, question: str, url: str = "", image_path: str = "") -> dict:
        """Create one pending question.

        Args:
            task_id: Task that asked.
            intent_id: Intent that must resume with the answer.
            question: Operator-facing question.
            url: Optional page the operator should complete.
            image_path: Optional screenshot path recorded as text.

        Returns:
            The created question.

        Raises:
            ValueError: The question is empty.
        """
        text = str(question or "").strip()[:MAX_QUESTION_CHARS]
        if not text:
            raise ValueError("question is required")
        created: dict = {}

        def _mutate(payload: dict) -> None:
            payload.setdefault("items", {})
            payload["seq"] = int(payload.get("seq", 0)) + 1
            question_id = f"q{payload['seq']:04d}"
            created.update(
                {
                    "id": question_id,
                    "task_id": str(task_id or ""),
                    "intent_id": int(intent_id or 0),
                    "question": text,
                    "url": str(url or "")[:2000],
                    "image_path": str(image_path or "")[:1000],
                    "status": "pending",
                    "created": now_epoch(),
                    "updated": now_epoch(),
                    "answer": "",
                    "answered_by": "",
                }
            )
            payload["items"][question_id] = created

        update_json(self._path, _mutate, {"seq": 0, "items": {}})
        return dict(created)

    def get(self, question_id: str) -> dict | None:
        """Return one question by id."""
        item = (self._read().get("items") or {}).get(str(question_id or ""))
        return dict(item) if isinstance(item, dict) else None

    def list(self, task_id: str = "", status: str = "") -> list[dict]:
        """Return questions filtered by task and/or status, oldest first."""
        items = [dict(item) for item in (self._read().get("items") or {}).values() if isinstance(item, dict)]
        if task_id:
            items = [item for item in items if str(item.get("task_id", "")) == str(task_id)]
        if status:
            items = [item for item in items if str(item.get("status", "")) == str(status)]
        return sorted(items, key=lambda item: float(item.get("created", 0.0) or 0.0))

    def pending(self, task_id: str = "", timeout_sec: int = 0) -> list[dict]:
        """Return pending questions, expiring stale ones first when asked."""
        if timeout_sec and int(timeout_sec) > 0:
            self.expire(int(timeout_sec))
        return self.list(task_id, "pending")

    def answer(self, question_id: str, text: str, actor: str = "operator") -> dict:
        """Mark one pending question answered.

        Args:
            question_id: Question id.
            text: Operator answer.
            actor: Who answered.

        Returns:
            The answered question.

        Raises:
            KeyError: Unknown question.
            ValueError: Empty answer or non-pending question.
        """
        body = str(text or "").strip()[:MAX_ANSWER_CHARS]
        if not body:
            raise ValueError("answer text is required")
        answered: dict = {}

        def _mutate(payload: dict) -> None:
            item = (payload.get("items") or {}).get(str(question_id or ""))
            if not isinstance(item, dict):
                raise KeyError(f"unknown question: {question_id}")
            if str(item.get("status", "")) != "pending":
                raise ValueError(f"question {question_id} is {item.get('status')}, not pending")
            item.update(
                {
                    "status": "answered",
                    "answer": body,
                    "answered_by": str(actor or "operator")[:64],
                    "updated": now_epoch(),
                }
            )
            answered.update(item)

        update_json(self._path, _mutate, {"seq": 0, "items": {}})
        return dict(answered)

    def expire(self, timeout_sec: int = DEFAULT_TIMEOUT_SEC) -> int:
        """Expire pending questions older than the timeout.

        Args:
            timeout_sec: Age in seconds; non-positive disables expiry.

        Returns:
            Number of expired questions.
        """
        if int(timeout_sec or 0) <= 0:
            return 0
        cutoff = now_epoch() - int(timeout_sec)
        expired = 0

        def _mutate(payload: dict) -> None:
            nonlocal expired
            for item in (payload.get("items") or {}).values():
                if not isinstance(item, dict):
                    continue
                if str(item.get("status", "")) == "pending" and float(item.get("created", 0.0) or 0.0) < cutoff:
                    item["status"] = "expired"
                    item["updated"] = now_epoch()
                    expired += 1

        update_json(self._path, _mutate, {"seq": 0, "items": {}})
        return expired

    def cancel(self, question_id: str, actor: str = "operator") -> dict:
        """Cancel one pending question.

        Args:
            question_id: Question id.
            actor: Who cancelled it.

        Returns:
            The cancelled question.

        Raises:
            KeyError: Unknown question.
            ValueError: The question is not pending.
        """
        cancelled: dict = {}

        def _mutate(payload: dict) -> None:
            item = (payload.get("items") or {}).get(str(question_id or ""))
            if not isinstance(item, dict):
                raise KeyError(f"unknown question: {question_id}")
            if str(item.get("status", "")) != "pending":
                raise ValueError(f"question {question_id} is {item.get('status')}, not pending")
            item.update({"status": "cancelled", "answered_by": str(actor or "")[:64], "updated": now_epoch()})
            cancelled.update(item)

        update_json(self._path, _mutate, {"seq": 0, "items": {}})
        return dict(cancelled)


def browser_status(url: str) -> dict:
    """Return the synced-browser identity status for a question URL.

    Args:
        url: Page the operator should complete.

    Returns:
        ``{"host", "synced", "cookies", "synced_at"}``; values are never read.
    """
    host = _host(url)
    if not host:
        return {"host": "", "synced": False, "cookies": 0, "synced_at": 0.0}
    try:
        from modules import browser_sync

        return browser_sync.host_sync_status(host)
    except Exception:
        return {"host": host, "synced": False, "cookies": 0, "synced_at": 0.0}


def answer_question(
    question_id: str,
    text: str = "",
    actor: str = "operator",
    require_browser_sync: bool = False,
    resume_task: bool = True,
) -> dict:
    """Answer one question, reopen its intent and deliver the answer as a steer.

    Args:
        question_id: Question id.
        text: Operator answer; optional when the browser session is synced.
        actor: Who answered.
        require_browser_sync: Refuse unless the synced browser has cookies for
            the question's host.
        resume_task: Resume a paused task before waking it.

    Returns:
        Mapping with the answered question, browser status, reopen state and
        task status.

    Raises:
        KeyError: Unknown question.
        ValueError: Empty answer, no synced session when required, or a
            non-pending question.
    """
    store = OperatorQuestionStore()
    item = store.get(question_id)
    if item is None:
        raise KeyError(f"unknown question: {question_id}")
    sync = browser_status(str(item.get("url", "")))
    body = str(text or "").strip()
    if require_browser_sync:
        if not sync.get("host"):
            raise ValueError("this question has no URL; a browser hand-off cannot be checked")
        if not sync.get("synced"):
            raise ValueError(
                f"no synced browser session for {sync['host']} yet; complete the page with the "
                "browser_sync extension loaded, then answer again"
            )
        if not body:
            body = (
                f"Browser step completed by the operator for {sync['host']}; "
                f"{sync['cookies']} synced cookie(s) are available to the proxy."
            )
    if not body:
        raise ValueError("answer text is required")
    answered = store.answer(question_id, body, actor=actor)
    task_id = str(answered.get("task_id", ""))
    intent_id = int(answered.get("intent_id", 0) or 0)
    reopened = False
    task_status = ""
    try:
        from modules.lazy_loop import ActivityLog, ExplorationGraph, TaskStore, wake_task
        from modules.loop.vocabulary import INTENT_OPEN_STATES

        graph = ExplorationGraph(task_id)
        node = graph.get(intent_id)
        if node is not None and node.kind == "intent" and node.state not in INTENT_OPEN_STATES:
            graph.set_state(intent_id, "open")
            reopened = True
        task_store = TaskStore()
        note = body
        if sync.get("synced"):
            note += f" [browser session for {sync['host']} is synced; the proxy reuses it]"
        task_store.steer(task_id, intent_id, f"Operator answer to {question_id}: {note}")
        record = task_store.get(task_id) or {}
        task_status = str(record.get("status", ""))
        if resume_task and task_status == "paused":
            task_store.resume(task_id)
            task_status = "running"
        ActivityLog(task_id).emit(
            "operator",
            "answer",
            f"{question_id} (intent #{intent_id}): {body[:300]}",
            intent_id=intent_id,
        )
        wake_task(task_id)
    except Exception:
        pass
    return {
        "question": answered,
        "browser_sync": sync,
        "intent_reopened": reopened,
        "task_status": task_status,
    }

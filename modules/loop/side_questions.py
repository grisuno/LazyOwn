"""Side-question store extracted from ``modules.lazy_loop``.

``SideQuestions`` captures operator questions asked mid-run and their
answers, persisted next to the task stores.

Dependency access is explicit: the class takes an optional
:class:`SideQuestionServices` bundle instead of reaching into the host
module on every call. :func:`default_services` is the single remaining
seam to ``modules.lazy_loop`` and exists only so existing call sites and
test patches keep working during the module-by-module migration.

``modules.lazy_loop`` re-exports the class under its historical name.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class SideQuestionServices:
    """Explicit dependencies of :class:`SideQuestions`.

    Attributes:
        graph_factory: Builds the exploration graph for a task id.
        activity_factory: Builds the activity log for a task id.
        store_path: Resolves a store file name to its session path.
        load_json: Reads a JSON mapping with a default.
        save_json: Persists a JSON mapping.
        now: Returns the current timestamp string.
    """

    graph_factory: Callable[[str], Any]
    activity_factory: Callable[[str], Any]
    store_path: Callable[[str], Path]
    load_json: Callable[..., Any]
    save_json: Callable[..., None]
    now: Callable[[], str]


def default_services() -> SideQuestionServices:
    """Return the host-backed services (the only ``lazy_loop`` seam left).

    Returns:
        Services delegating to ``modules.lazy_loop`` at call time so the
        historical test seams (patching ``lazy_loop._store_path`` and
        friends) keep working until each consumer is migrated.
    """
    from modules import lazy_loop

    return SideQuestionServices(
        graph_factory=lazy_loop.ExplorationGraph,
        activity_factory=lazy_loop.ActivityLog,
        store_path=lazy_loop._store_path,
        load_json=lazy_loop._load_json,
        save_json=lazy_loop._save_json,
        now=lazy_loop._now,
    )


class SideQuestions:
    """Bounded side-question Q&A over task context like sidequestion/.

    Every exchange persists to ``sidequestions_<task>.json`` under its
    session (default ``btw``) so side threads survive restarts and stay
    out of the mainline transcript.
    """

    BUDGET_CHARS = 6000

    def __init__(self, services: SideQuestionServices | None = None) -> None:
        """Bind the dependency bundle (host defaults when omitted)."""
        self._services = services

    def _svc(self) -> SideQuestionServices:
        """Return the injected services or the host-backed defaults."""
        return self._services or default_services()

    def ask(self, task_id: str, question: str, pool=None, session: str = "btw") -> dict:
        """Answer from graph overview + recent trace within a char budget."""
        svc = self._svc()
        graph = svc.graph_factory(task_id)
        activity = svc.activity_factory(task_id)
        context = json.dumps(graph.overview(), ensure_ascii=False)[:3000]
        trace = "\n".join(str(r.get("text", ""))[:200] for r in activity.read(10))
        budget = f"{context}\n{trace}"[: self.BUDGET_CHARS]
        answer = ""
        if pool is not None:
            from modules.loop.model_stream import ModelDeltaSink

            sink = ModelDeltaSink(lambda chunk: activity.emit("sidequestion", "stream", chunk))
            answer = pool.complete(
                f"Context:\n{budget}\n\nQuestion: {question[:500]}",
                task_id=task_id,
                on_delta=sink,
            )
        if not answer:
            needle = (question or "").lower()
            hits = activity.search(question)[:3] if needle else []
            if hits:
                answer = " | ".join(str(h.get("text", ""))[:300] for h in hits)
            else:
                view = graph.overview()
                answer = (
                    f"task {task_id}: {view.get('nodes', 0)} nodes, "
                    f"{view.get('facts', 0)} facts, {view.get('findings', 0)} findings; "
                    f"top intents: " + "; ".join(i["text"][:80] for i in view.get("intents", [])[-3:])
                )
        svc.activity_factory(task_id).emit("sidequestion", "answer", f"Q: {question[:200]} A: {answer[:500]}")
        session = (session or "btw")[:80]
        path = svc.store_path(f"sidequestions_{task_id}.json")
        payload = svc.load_json(path, {"seq": 0, "items": []})
        payload["seq"] = int(payload.get("seq", 0)) + 1
        payload.setdefault("items", []).append(
            {
                "id": payload["seq"],
                "session": session,
                "ts": svc.now(),
                "question": question[:500],
                "answer": answer[:2000],
                "budget": len(budget),
            }
        )
        svc.save_json(path, payload)
        return {
            "question": question[:500],
            "answer": answer[:2000],
            "budget": len(budget),
            "session": session,
            "id": payload["seq"],
        }

    def history(self, task_id: str, session: str = "", limit: int = 50) -> list[dict]:
        """Return persisted side exchanges, optionally one session only."""
        svc = self._svc()
        payload = svc.load_json(svc.store_path(f"sidequestions_{task_id}.json"), {"items": []})
        items = list(payload.get("items", []))
        if session:
            items = [i for i in items if str(i.get("session", "")) == session]
        return items[-max(1, int(limit or 50)) :]

    def sessions(self, task_id: str) -> list[str]:
        """Return side-question session names for a task."""
        seen = []
        for item in self.history(task_id, limit=2000):
            name = str(item.get("session", "btw") or "btw")
            if name not in seen:
                seen.append(name)
        return seen


__all__ = ["SideQuestionServices", "SideQuestions", "default_services"]

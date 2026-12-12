"""Side-question store extracted from ``modules.lazy_loop``.

``SideQuestions`` captures operator questions asked mid-run and their
answers, persisted next to the task stores. The LLM pool and store shims
resolve through ``_host()`` at call time so their seams keep working.

``modules.lazy_loop`` re-exports the class under its historical name.
"""

from __future__ import annotations


import json


def _host():
    """Return the host module for call-time lookups of shared state."""
    from modules import lazy_loop

    return lazy_loop


class SideQuestions:
    """Bounded side-question Q&A over task context like sidequestion/.

    Every exchange persists to ``sidequestions_<task>.json`` under its
    session (default ``btw``) so side threads survive restarts and stay
    out of the mainline transcript.
    """

    BUDGET_CHARS = 6000

    def ask(self, task_id: str, question: str, pool: _host().LlmPool | None = None, session: str = "btw") -> dict:
        """Answer from graph overview + recent trace within a char budget."""
        graph = _host().ExplorationGraph(task_id)
        activity = _host().ActivityLog(task_id)
        context = json.dumps(graph.overview(), ensure_ascii=False)[:3000]
        trace = "\n".join(str(r.get("text", ""))[:200] for r in activity.read(10))
        budget = f"{context}\n{trace}"[: self.BUDGET_CHARS]
        answer = ""
        if pool is not None:
            answer = pool.complete(f"Context:\n{budget}\n\nQuestion: {question[:500]}")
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
        _host().ActivityLog(task_id).emit("sidequestion", "answer", f"Q: {question[:200]} A: {answer[:500]}")
        session = (session or "btw")[:80]
        path = _host()._store_path(f"sidequestions_{task_id}.json")
        payload = _host()._load_json(path, {"seq": 0, "items": []})
        payload["seq"] = int(payload.get("seq", 0)) + 1
        payload.setdefault("items", []).append(
            {
                "id": payload["seq"],
                "session": session,
                "ts": _host()._now(),
                "question": question[:500],
                "answer": answer[:2000],
                "budget": len(budget),
            }
        )
        _host()._save_json(path, payload)
        return {
            "question": question[:500],
            "answer": answer[:2000],
            "budget": len(budget),
            "session": session,
            "id": payload["seq"],
        }

    def history(self, task_id: str, session: str = "", limit: int = 50) -> list[dict]:
        """Return persisted side exchanges, optionally one session only."""
        payload = _host()._load_json(_host()._store_path(f"sidequestions_{task_id}.json"), {"items": []})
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

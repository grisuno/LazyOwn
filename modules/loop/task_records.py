"""Task record stores extracted from ``modules.lazy_loop``.

``TaskArchive`` and ``TaskChat`` persist a finished task's archive and its
operator chat transcript. The persistence shims resolve the leaf modules
at call time, keeping the historical ``modules.loop.paths`` test seams.
``modules.lazy_loop`` re-exports both classes under their historical
names.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path

from modules.loop import paths as paths_leaf
from modules.loop.vocabulary import DEFAULT_PRIORITY


def _host():
    """Return the host module for call-time lookups of shared state."""
    from modules import lazy_loop

    return lazy_loop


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


class TaskArchive:
    """Task snapshot vault like task_archives: save/list/restore/stats."""

    def save(self, task_id: str) -> dict:
        """Snapshot task record + graph + activity tail into one archive."""
        from modules.lazy_loop import TaskStore as _Store

        store = _Store()
        record = store.get(task_id) or {}
        graph = _host().ExplorationGraph(task_id)
        payload = {
            "task_id": task_id,
            "ts": _now(),
            "task": record,
            "nodes": [asdict(n) for n in graph.nodes.values()],
            "edges": [asdict(e) for e in graph.edges],
            "anchors": list(graph.anchors),
            "activity": _host().ActivityLog(task_id).read(200),
            "todos": _host().TodoStore(task_id).as_list(),
        }
        dest = _store_path(f"archive_{task_id}_{int(_now())}.json")
        dest.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
        return {"path": str(dest), "nodes": len(payload["nodes"])}

    def list(self) -> list[dict]:
        """Return archive snapshots with task + node counts."""
        out = []
        try:
            paths = sorted(paths_leaf.STORE_DIR.glob("archive_*.json"))
        except OSError:
            return []
        for path in paths[-50:]:
            try:
                payload = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            out.append(
                {
                    "path": str(path),
                    "task_id": payload.get("task_id", ""),
                    "nodes": len(payload.get("nodes", [])),
                    "ts": payload.get("ts", 0.0),
                }
            )
        return out

    def restore(self, path: str) -> str:
        """Restore one archive as a NEW task; returns the new task id.

        Nodes, edges, anchors, scope and constraints all come back, so a
        restored task keeps the exact exploration structure and
        authorization surface of the archived one (nothing is dropped).

        The archive path is untrusted: it must resolve inside the loop
        store directory and name an ``archive_*.json`` snapshot.

        Raises:
            ValueError: When the path escapes the store or is not an archive.
        """
        from modules.lazy_loop import TaskStore as _Store

        try:
            archive = Path(paths_leaf.STORE_DIR).resolve() / Path(path).name
            archive = Path(os.path.realpath(archive))
            store_root = Path(os.path.realpath(paths_leaf.STORE_DIR))
        except (OSError, ValueError) as exc:
            raise ValueError(f"invalid archive path: {path!r}") from exc
        if archive.parent != store_root or not archive.name.startswith("archive_") or archive.suffix != ".json":
            raise ValueError(f"not a task archive: {path!r}")
        payload = json.loads(archive.read_text())
        archived = dict(payload.get("task") or {})
        store = _Store()
        task = store.create(
            str(archived.get("goal", "restored")), str(archived.get("description", "") or "restored from archive")
        )
        for item in archived.get("scope", []) or []:
            try:
                store.add_scope(
                    task.task_id,
                    str(item.get("kind", "")),
                    str(item.get("value", "")),
                    str(item.get("reason", "restored")),
                )
            except (KeyError, ValueError):
                continue
        for item in archived.get("constraints", []) or []:
            try:
                store.add_constraint(task.task_id, str(item.get("type", "deny")), str(item.get("text", "")))
            except (KeyError, ValueError):
                continue
        graph = _host().ExplorationGraph(task.task_id)
        id_map: dict[int, int] = {}
        for node in payload.get("nodes", []):
            try:
                restored = graph.add_node(
                    node.get("kind", "fact"),
                    node.get("text", ""),
                    state=node.get("state", "done"),
                    priority=int(node.get("priority", DEFAULT_PRIORITY)),
                    meta=dict(node.get("meta", {})),
                )
                id_map[int(node.get("node_id", 0))] = restored.node_id
            except (ValueError, TypeError):
                continue
        for edge in payload.get("edges", []):
            src = id_map.get(int(edge.get("src", 0)))
            dst = id_map.get(int(edge.get("dst", 0)))
            if src and dst:
                try:
                    graph.add_edge(src, dst, str(edge.get("kind", "spawns")))
                except (KeyError, ValueError):
                    continue
        for anchor in payload.get("anchors", []) or []:
            try:
                old_node = int(anchor.get("node_id", 0))
                asset_id = int(anchor.get("asset_id", 0))
            except (AttributeError, TypeError, ValueError):
                continue
            mapped = id_map.get(old_node)
            if mapped:
                try:
                    graph.anchor(mapped, asset_id)
                except (KeyError, ValueError):
                    continue
        _host().ActivityLog(task.task_id).emit("engine", "archive", f"restored from {path}")
        return task.task_id

    def stats(self) -> dict:
        """Aggregate counts across archives like archive aggregate stats."""
        items = self.list()
        return {"archives": len(items), "nodes": sum(i.get("nodes", 0) for i in items)}


class TaskChat:
    """Persistent per-task conversation like conversation/: say/log/clear.

    Turns carry a session name (default ``main``) so one task holds many
    independent dialogue sessions that never interleave.
    """

    def say(self, task_id: str, text: str, pool=None, session: str = "main") -> dict:
        """Append a human turn and answer from task context; returns both."""
        path = _store_path(f"chat_{task_id}.jsonl")
        question = (text or "").strip()[:1000]
        if not question:
            raise ValueError("message is required")
        session = (session or "main")[:80]
        with path.open("a") as handle:
            handle.write(
                json.dumps({"ts": _now(), "role": "human", "text": question, "session": session}, ensure_ascii=False)
                + "\n"
            )
        answer = ""
        if pool is not None:
            try:
                history = "\n".join(
                    f"{r.get('role')}: {str(r.get('text', ''))[:200]}" for r in self.log(task_id, 6, session=session)
                )
                view = _host().ExplorationGraph(task_id).overview()
                from modules.loop.model_stream import ModelDeltaSink

                sink = ModelDeltaSink(
                    lambda chunk: _host().ActivityLog(task_id).emit("chat", "stream", chunk)
                )
                answer = pool.complete(
                    f"Task {task_id} context: {json.dumps(view)[:1500]}\n"
                    f"History:\n{history}\nHuman: {question}\nAnswer briefly.",
                    task_id=task_id,
                    on_delta=sink,
                )
            except Exception:
                answer = ""
        if not answer:
            view = _host().ExplorationGraph(task_id).overview()
            answer = (
                f"task {task_id}: {view.get('facts', 0)} facts, "
                f"{view.get('findings', 0)} findings; "
                f"pending intents: {len(view.get('pending', []))}. "
                f"Ask with lazy_ask for bounded Q&A or steer with lazy_hint."
            )
        with path.open("a") as handle:
            handle.write(
                json.dumps(
                    {"ts": _now(), "role": "assistant", "text": answer[:2000], "session": session}, ensure_ascii=False
                )
                + "\n"
            )
        _host().ActivityLog(task_id).emit("chat", "turn", f"Q: {question[:160]} A: {answer[:160]}")
        return {"question": question, "answer": answer[:2000], "session": session}

    def log(self, task_id: str, limit: int = 20, session: str = "") -> list[dict]:
        """Return recent conversation turns, optionally one session only."""
        out = _read_jsonl(_store_path(f"chat_{task_id}.jsonl"), max(1, 2000 if session else limit))
        if session:
            out = [r for r in out if str(r.get("session", "main")) == session]
        return out[-max(1, limit) :]

    def sessions(self, task_id: str) -> list[str]:
        """Return session names active in a task."""
        seen = []
        for turn in self.log(task_id, 2000):
            name = str(turn.get("session", "main") or "main")
            if name not in seen:
                seen.append(name)
        return seen

    def _meta_path(self, task_id: str):
        return _store_path(f"chat_meta_{task_id}.json")

    def _meta(self, task_id: str) -> dict:
        raw = _load_json(self._meta_path(task_id), {"sessions": {}})
        sessions = raw.get("sessions") if isinstance(raw, dict) else {}
        return {"sessions": dict(sessions or {}) if isinstance(sessions, dict) else {}}

    def _save_meta(self, task_id: str, meta: dict) -> None:
        _save_json(self._meta_path(task_id), {"sessions": dict(meta.get("sessions") or {})})

    def conversations(self, task_id: str) -> list[dict]:
        """Return sessions with pin/title metadata and last activity."""
        meta = self._meta(task_id)
        turns = self.log(task_id, 5000)
        stats: dict[str, dict] = {}
        for turn in turns:
            name = str(turn.get("session", "main") or "main")
            entry = stats.setdefault(name, {"session": name, "turns": 0, "last_ts": 0.0})
            entry["turns"] += 1
            entry["last_ts"] = max(entry["last_ts"], float(turn.get("ts", 0.0) or 0.0))
        for name in self.sessions(task_id):
            stats.setdefault(name, {"session": name, "turns": 0, "last_ts": 0.0})
        for name in meta["sessions"]:
            stats.setdefault(name, {"session": name, "turns": 0, "last_ts": 0.0})
        rows = []
        for name, row in stats.items():
            info = meta["sessions"].get(name) or {}
            rows.append(
                {
                    "session": name,
                    "title": str(info.get("title") or name),
                    "pinned": bool(info.get("pinned")),
                    "turns": int(row.get("turns", 0)),
                    "last_ts": float(row.get("last_ts", 0.0)),
                }
            )
        rows.sort(key=lambda item: (not item["pinned"], -item["last_ts"], item["session"]))
        return rows

    def update_conversation(
        self,
        task_id: str,
        session: str,
        *,
        pinned: bool | None = None,
        title: str | None = None,
    ) -> dict:
        """Pin, unpin or rename one conversation session."""
        name = str(session or "main").strip()[:80] or "main"
        meta = self._meta(task_id)
        info = dict(meta["sessions"].get(name) or {})
        if pinned is not None:
            info["pinned"] = bool(pinned)
        if title is not None:
            new_title = str(title or "").strip()[:120]
            info["title"] = new_title or name
        info["updated"] = _now()
        meta["sessions"][name] = info
        self._save_meta(task_id, meta)
        return {"session": name, **info}

    def remove(self, task_id: str, session: str) -> bool:
        """Delete one conversation's turns and metadata."""
        name = str(session or "main").strip()[:80] or "main"
        removed = self.clear(task_id, name)
        meta = self._meta(task_id)
        if name in meta["sessions"]:
            meta["sessions"].pop(name, None)
            self._save_meta(task_id, meta)
            removed = True
        return removed

    def clear(self, task_id: str, session: str = "") -> bool:
        """Drop one session's turns, or the whole log when session is empty."""
        path = _store_path(f"chat_{task_id}.jsonl")
        if not session:
            try:
                path.unlink()
                return True
            except OSError:
                return False
        try:
            lines = path.read_text().splitlines()
        except OSError:
            return False
        kept = []
        dropped = False
        for line in lines:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if str(record.get("session", "main")) == session:
                dropped = True
                continue
            kept.append(line)
        if not dropped:
            return False
        path.write_text("\n".join(kept) + ("\n" if kept else ""))
        return True

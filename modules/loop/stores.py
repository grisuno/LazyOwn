"""Task stores and operator notification for the LazyOwn loop.

One contract per family, extracted from the ``modules/lazy_loop`` god
module: the task registry (``TaskStore``), the goal-breakdown stores
(``TodoStore`` / ``TaskTemplate`` / ``TaskCategory``), the operator
interaction queues (``InterceptQueue`` / ``CompanyScope``), the tool
favourites registry (``ToolCatalog``) and the finding event fan-out
(``Notifier``).

The private store helpers (``_store_path``, ``_load_json``, ...) resolve
through :mod:`modules.loop.paths` at call time; the shared test seam is
the leaf module itself (patch ``STORE_DIR`` / ``_store_path`` there).
"""

from __future__ import annotations

import json
import logging
import os
import ssl
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from modules.loop.channel_secrets import _decrypt_channel_secret, _encrypt_channel_secret
from modules.loop.vocabulary import CONSTRAINT_SCOPES, CONSTRAINT_TYPES, SEV_RANK, TASK_STATUSES

_LOG = logging.getLogger("modules.lazy_loop")
INTERCEPT_TIMEOUT_SEC = 30.0


def _now() -> float:
    from modules.loop.paths import now_epoch as _impl

    return _impl()


def _update_json(path: Path, mutate, default: dict) -> dict:
    """Run one read-modify-write under the cross-process lock.

    Delegates to :func:`core.atomic_store.update_json` so two processes
    never lose each other's update on a shared store file.

    Args:
        path: Store file path.
        mutate: Callable mutating the loaded document in place.
        default: Document when the file is absent or corrupt.

    Returns:
        The persisted document.
    """
    from core.atomic_store import update_json

    return update_json(path, mutate, default)


def _store_path(name: str) -> Path:
    from modules.loop.paths import store_path as _impl

    return _impl(name)


def _load_json(path: Path, default: dict) -> dict:
    from modules.loop.paths import load_json as _impl

    return _impl(path, default)


def _save_json(path: Path, payload: dict) -> None:
    from modules.loop.paths import save_json as _impl

    _impl(path, payload)


def _restrict_file(path: Path) -> None:
    from modules.loop.paths import restrict_file as _impl

    _impl(path)


@dataclass
class LazyTask:
    """Lifecycle record for one autonomous engagement."""

    task_id: str
    goal: str
    description: str = ""
    status: str = "running"
    created: float = field(default_factory=_now)
    updated: float = field(default_factory=_now)


class TodoStore:
    """Per-task shared planner scratchpad for serial exploit chains."""

    def __init__(self, task_id: str) -> None:
        """Load persisted todos."""
        self.task_id = task_id
        self._path = _store_path(f"todos_{task_id}.json")
        raw = _load_json(self._path, {"items": []})
        self.items: list[dict] = raw.get("items", [])

    def add(self, text: str) -> dict:
        """Append a serial step and return it."""
        item = {"id": len(self.items) + 1, "text": text.strip(), "state": "pending", "ts": _now()}

        def _append(payload: dict) -> None:
            items = payload.setdefault("items", [])
            item["id"] = len(items) + 1
            items.append(dict(item))

        _update_json(self._path, _append, {"items": []})
        self.items = _load_json(self._path, {"items": []}).get("items", [])
        return item

    def complete(self, item_id: int) -> bool:
        """Mark step done."""
        found = {"ok": False}

        def _mark(payload: dict) -> None:
            for item in payload.get("items", []):
                if int(item.get("id", 0)) == int(item_id):
                    item["state"] = "done"
                    found["ok"] = True
                    return

        _update_json(self._path, _mark, {"items": []})
        if found["ok"]:
            self.items = _load_json(self._path, {"items": []}).get("items", [])
        return found["ok"]

    def next_pending(self) -> dict | None:
        """Return first pending step."""
        for item in self.items:
            if item.get("state") == "pending":
                return item
        return None

    def as_list(self) -> list[dict]:
        """Return all steps."""
        return list(self.items)

    def replace(self, items: list) -> list[dict]:
        """Replace the whole todo list with a planner-authored plan.

        The planner owns the serial attack chain and rewrites it across wakes,
        mirroring LazyOwn's shared todolist. Entries may be plain strings or
        ``{"text", "state"}`` mappings; ids are assigned in order.

        Args:
            items: Ordered todo entries from the planner tool.

        Returns:
            The persisted list of normalised todo items.
        """
        normalised: list[dict] = []
        for raw in items or []:
            if isinstance(raw, dict):
                text = str(raw.get("text", "") or "").strip()
                state = str(raw.get("state", "pending") or "pending").strip().lower()
            else:
                text = str(raw or "").strip()
                state = "pending"
            if not text:
                continue
            if state not in ("pending", "in_progress", "done"):
                state = "pending"
            normalised.append(
                {
                    "id": len(normalised) + 1,
                    "text": text[:240],
                    "state": state,
                    "ts": _now(),
                }
            )
        _save_json(self._path, {"items": normalised})
        self.items = normalised
        return list(self.items)


class TaskStore:
    """Registry of tasks, goals, constraints, hints, scope, findings."""

    def __init__(self) -> None:
        """Load task registry."""
        self._path = _store_path("tasks.json")
        self._raw = _load_json(self._path, {"seq": 0, "tasks": {}})

    def _persist(self) -> None:
        """Persist the in-memory registry document.

        The mutation helpers use :meth:`_mutate` (locked read-modify-write);
        this entry point exists for callers that mutate a record returned by
        :meth:`get` and then persist the whole document.
        """
        _save_json(self._path, self._raw)

    def _mutate(self, fn):
        """Run one registry mutation under the cross-process lock.

        Args:
            fn: Callable receiving the freshest registry document and
                returning the mutation result.

        Returns:
            Whatever ``fn`` returned.
        """
        outcome: dict = {}

        def _apply(payload: dict) -> None:
            self._raw = payload
            outcome["value"] = fn(payload)

        _update_json(self._path, _apply, {"seq": 0, "tasks": {}})
        return outcome.get("value")

    def create(self, goal: str, description: str = "") -> LazyTask:
        """Create task record and return it."""

        def _create(payload: dict) -> LazyTask:
            seq = int(payload.get("seq", 0)) + 1
            payload["seq"] = seq
            task_id = f"t{seq:04d}"
            task = LazyTask(task_id=task_id, goal=goal.strip(), description=description.strip())
            payload.setdefault("tasks", {})[task_id] = {
                **asdict(task),
                "name": "",
                "pinned": False,
                "constraints": [],
                "scope": [],
                "steer": {},
                "killed": [],
                "owner_pid": os.getpid(),
            }
            return task

        return self._mutate(_create)

    def get(self, task_id: str) -> dict | None:
        """Return raw task record or None."""
        return self._raw.get("tasks", {}).get(task_id)

    def list(self) -> list[dict]:
        """Return all task records."""
        return sorted(self._raw.get("tasks", {}).values(), key=lambda t: t.get("task_id", ""))

    def set_fields(self, task_id: str, values: dict[str, Any]) -> bool:
        """Persist bounded metadata fields on an existing task record.

        Args:
            task_id: Task whose record is updated.
            values: Mapping of field names to JSON-safe values.

        Returns:
            True when the task existed and was updated.
        """
        fields = {str(key): value for key, value in (values or {}).items() if str(key)}

        def _apply(payload: dict) -> bool:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                return False
            record.update(fields)
            record["updated"] = _now()
            return True

        return bool(self._mutate(_apply))

    def set_status(self, task_id: str, status: str) -> bool:
        """Update task status through the transition FSM."""
        from modules.loop.task_fsm import require_transition

        if status not in TASK_STATUSES:
            raise ValueError(f"unknown status: {status}")

        def _set(payload: dict) -> bool:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                return False
            current = str(record.get("status", "running"))
            require_transition(current, status)
            record["status"] = status
            record["updated"] = _now()
            return True

        return bool(self._mutate(_set))

    def pause(self, task_id: str) -> bool:
        """Pause planner and workers like the planner Engine.Pause."""
        from modules.loop.task_fsm import InvalidTaskTransition

        try:
            return self.set_status(task_id, "paused")
        except InvalidTaskTransition:
            return False

    def resume(self, task_id: str) -> bool:
        """Resume a paused task back to running like the planner resumeTask."""
        record = self.get(task_id)
        if record is None:
            return False
        if record.get("status") not in ("paused", "queued", "exhausted"):
            return True
        return self.set_status(task_id, "running")

    def delete(self, task_id: str) -> bool:
        """Remove task record; per-task graph files are cleaned by caller."""

        def _delete(payload: dict) -> bool:
            tasks = payload.get("tasks", {})
            if task_id not in tasks:
                return False
            del tasks[task_id]
            return True

        return bool(self._mutate(_delete))

    def active_count(self, exclude: str = "") -> int:
        """Return how many tasks are currently running."""
        return sum(1 for task in self.list() if task.get("status") == "running" and task.get("task_id") != exclude)

    def queue(self) -> list[dict]:
        """Return queued tasks in FIFO arrival order."""
        items = [task for task in self.list() if task.get("status") == "queued"]
        return sorted(items, key=lambda task: (float(task.get("queued_at", 0.0) or 0.0), str(task.get("task_id", ""))))

    def enqueue(self, task_id: str) -> bool:
        """Mark a task queued with its arrival stamp."""
        from modules.loop.task_fsm import InvalidTaskTransition, require_transition

        def _enqueue(payload: dict) -> bool:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                return False
            record["queued_at"] = _now()
            try:
                require_transition(str(record.get("status", "running")), "queued")
            except InvalidTaskTransition:
                return False
            record["status"] = "queued"
            record["updated"] = _now()
            return True

        return bool(self._mutate(_enqueue))

    def dequeue_next(self, order=None) -> dict | None:
        """Pop one queued task, mark it running and return it.

        Args:
            order: Optional callable taking the FIFO-ordered queue and
                returning it reordered; the first element is dequeued. When
                None the oldest queued task is popped (FIFO).

        Returns:
            The dequeued task record, or None when the queue is empty.

        Raises:
            InvalidTaskTransition: When the stored status drifted away
                from the queued state between listing and dequeuing.
        """
        items = self.queue()
        if not items:
            return None
        if order is not None:
            try:
                reordered = list(order(items))
                if reordered:
                    items = reordered
            except Exception:
                _LOG.debug("queue order callback failed, keeping FIFO order")
        record = items[0]

        def _dequeue(payload: dict) -> dict | None:
            from modules.loop.task_fsm import require_transition

            current = payload.get("tasks", {}).get(record["task_id"])
            if current is None or current.get("status") != "queued":
                return None
            require_transition("queued", "running")
            current["status"] = "running"
            current["updated"] = _now()
            return dict(current)

        return self._mutate(_dequeue)

    def _refresh(self) -> None:
        """Reload the registry so concurrent store instances stay coherent."""
        self._raw = _load_json(self._path, {"seq": 0, "tasks": {}})

    def set_llm_chain(
        self, task_id: str, members: list[dict], active: int = 0, rotate: bool = False
    ) -> dict:
        """Bind a per-task LLM chain with a failover cursor.

        Args:
            task_id: Task to bind.
            members: Chain specs (name/model/priority dicts).
            active: Starting member index.
            rotate: Enable per-intent round-robin head selection.

        Returns:
            Persisted chain state.

        Raises:
            KeyError: Unknown task.
        """
        self._refresh()

        def _bind(payload: dict) -> dict:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                raise KeyError(f"unknown task: {task_id}")
            state = {
                "members": [dict(member) for member in members],
                "active": max(0, int(active)),
                "rotate": bool(rotate),
                "exhausted": [],
                "revision": int((record.get("llm") or {}).get("revision", 0)) + 1,
            }
            record["llm"] = state
            record["updated"] = _now()
            return dict(state)

        return self._mutate(_bind)

    def llm_state(self, task_id: str) -> dict:
        """Return the task LLM chain state (empty when unbound)."""
        self._refresh()
        record = self.get(task_id) or {}
        state = dict(record.get("llm") or {})
        state.setdefault("rotate", False)
        state.setdefault("exhausted", [])
        return state

    def set_llm_rotation(self, task_id: str, enabled: bool) -> dict:
        """Toggle per-intent rotation on a bound task chain.

        Args:
            task_id: Task whose chain is updated.
            enabled: Whether to spread intents round-robin across members.

        Returns:
            Updated chain state (empty when unbound).
        """
        self._refresh()

        def _toggle(payload: dict) -> dict:
            record = payload.get("tasks", {}).get(task_id)
            state = dict((record or {}).get("llm") or {})
            if record is None or not state.get("members"):
                return {}
            state["rotate"] = bool(enabled)
            state["revision"] = int(state.get("revision", 1)) + 1
            record["llm"] = state
            record["updated"] = _now()
            return dict(state)

        return self._mutate(_toggle)

    def advance_llm(self, task_id: str, member: str = "") -> dict:
        """Advance the per-task active member after quota exhaustion.

        Args:
            task_id: Task whose chain rotates.
            member: Member that exhausted its quota; when supplied the cursor
                advances from that member rather than the stored active head.

        Returns:
            Updated chain state (empty when unbound).
        """
        self._refresh()

        def _advance(payload: dict) -> dict:
            record = payload.get("tasks", {}).get(task_id)
            state = dict((record or {}).get("llm") or {})
            members = state.get("members") or []
            if record is None or not members:
                return {}
            base = int(state.get("active", 0))
            if member:
                for index, item in enumerate(members):
                    if str(item.get("name", "")) == str(member):
                        base = index
                        break
                exhausted = [str(name) for name in state.get("exhausted", []) if str(name)]
                if str(member) not in exhausted:
                    exhausted.append(str(member))
                state["exhausted"] = exhausted
            exhausted_set = set(str(name) for name in state.get("exhausted", []))
            next_index = (base + 1) % len(members)
            for step in range(len(members)):
                candidate = (base + 1 + step) % len(members)
                if str(members[candidate].get("name", "")) not in exhausted_set:
                    next_index = candidate
                    break
            state["active"] = next_index
            state["revision"] = int(state.get("revision", 1)) + 1
            record["llm"] = state
            record["updated"] = _now()
            return dict(state)

        return self._mutate(_advance)

    def set_intent_blocked_reason(self, task_id: str, intent_id: int, reason: str) -> dict:
        """Record why one intent is blocked, without changing its state.

        Args:
            task_id: Owning task.
            intent_id: Intent the reason applies to.
            reason: Short reason token (for example ``llm_quota``).

        Returns:
            Updated ``{intent_id: reason}`` map; empty when the task is
            unknown.
        """
        self._refresh()

        def _block(payload: dict) -> dict:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                return {}
            blocked = dict(record.get("intent_blocked") or {})
            blocked[str(int(intent_id))] = str(reason or "")[:80]
            record["intent_blocked"] = blocked
            record["updated"] = _now()
            return dict(blocked)

        return self._mutate(_block)

    def intent_blocked_reason(self, task_id: str, intent_id: int) -> str:
        """Return the recorded blocked reason of one intent (empty if none)."""
        self._refresh()
        record = self.get(task_id) or {}
        return str((record.get("intent_blocked") or {}).get(str(int(intent_id)), ""))

    def set_skills(self, task_id: str, names: list[str], auto: bool | None = None) -> dict:
        """Pin skills for prompt injection and optionally toggle auto-match.

        Args:
            task_id: Task to update.
            names: Skill names pinned on the record.
            auto: Optional new value for keyword auto-matching.

        Returns:
            Dict with the pinned skills and auto flag.

        Raises:
            KeyError: Unknown task.
        """
        self._refresh()

        def _skills(payload: dict) -> dict:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                raise KeyError(f"unknown task: {task_id}")
            record["skills"] = [str(name)[:120] for name in names]
            if auto is not None:
                record["skills_auto"] = bool(auto)
            record["updated"] = _now()
            return {"skills": list(record["skills"]), "skills_auto": bool(record.get("skills_auto", True))}

        return self._mutate(_skills)

    def set_deadline(self, task_id: str, timeout_sec: float) -> bool:
        """Stamp absolute deadline like the planner deadline coordinator."""

        def _deadline(payload: dict) -> bool:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                return False
            record["deadline"] = _now() + max(0.0, float(timeout_sec)) if timeout_sec else 0.0
            record["updated"] = _now()
            return True

        return bool(self._mutate(_deadline))

    def set_turbo(self, task_id: str, enabled: bool) -> bool:
        """Set the per-task turbo approval switch.

        Args:
            task_id: Task identifier.
            enabled: Whether pending intercepts are approved automatically.

        Returns:
            True when the task exists and the switch was written.
        """

        def _turbo(payload: dict) -> bool:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                return False
            record["turbo"] = bool(enabled)
            record["updated"] = _now()
            return True

        return bool(self._mutate(_turbo))

    def set_launch_context(self, task_id: str, context: dict) -> bool:
        """Persist the validated launch options bound to one task.

        Args:
            task_id: Task identifier.
            context: Launch mapping; recognized keys are ``skills``,
                ``lab``, ``experiment`` and ``confirm_destructive``.

        Returns:
            True when the task exists and the context was written.
        """

        def _context(payload: dict) -> bool:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                return False
            current = record.get("launch_context")
            merged = dict(current) if isinstance(current, dict) else {}
            raw_skills = context.get("skills")
            if isinstance(raw_skills, (list, tuple)):
                merged["skills"] = [str(item).strip().lower() for item in raw_skills if str(item).strip()]
            for key in ("lab", "experiment"):
                if key in context and context[key] is not None:
                    merged[key] = str(context[key] or "").strip()
            if isinstance(context.get("confirm_destructive"), bool):
                merged["confirm_destructive"] = bool(context["confirm_destructive"])
            record["launch_context"] = merged
            record["updated"] = _now()
            return True

        return bool(self._mutate(_context))

    def launch_context(self, task_id: str) -> dict:
        """Return the persisted launch options for one task, or an empty dict.

        Args:
            task_id: Task identifier.

        Returns:
            Mapping with the stored launch keys.
        """
        try:
            record = self.get(task_id) or {}
        except Exception:
            return {}
        stored = record.get("launch_context")
        return dict(stored) if isinstance(stored, dict) else {}

    def set_coverage_mode(self, task_id: str, enabled: bool) -> bool:
        """Set the per-task coverage-first exploration mode.

        Args:
            task_id: Task identifier.
            enabled: Whether the planner receives the coverage frontier.

        Returns:
            True when the task exists and the switch was written.
        """

        def _coverage(payload: dict) -> bool:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                return False
            record["coverage_mode"] = bool(enabled)
            record["updated"] = _now()
            return True

        return bool(self._mutate(_coverage))

    def set_dreamer(self, task_id: str, enabled: bool) -> bool:
        """Set the per-task Dreamer consolidation switch.

        Args:
            task_id: Task identifier.
            enabled: Whether a settlement-time Dreamer pass may run.

        Returns:
            True when the task exists and the switch was written.
        """

        def _dreamer(payload: dict) -> bool:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                return False
            record["dreamer"] = bool(enabled)
            record["updated"] = _now()
            return True

        return bool(self._mutate(_dreamer))

    def expired(self, task_id: str) -> bool:
        """Report whether task deadline passed."""
        record = self.get(task_id) or {}
        deadline = float(record.get("deadline", 0.0) or 0.0)
        return bool(deadline) and _now() >= deadline

    def add_constraint(
        self, task_id: str, ctype: str, text: str, scope: str = "both", origin: str = "planner"
    ) -> dict:
        """Register allow/deny operation constraint like the planner set_constraints.

        Scope selects where the constraint injects: planner, worker or
        both (default). Reads take effect immediately each round.
        """
        if ctype not in CONSTRAINT_TYPES:
            raise ValueError(f"type must be one of {CONSTRAINT_TYPES}")
        if scope not in CONSTRAINT_SCOPES:
            raise ValueError(f"scope must be one of {CONSTRAINT_SCOPES}")
        if not str(text or "").strip():
            raise ValueError("constraint text is required")
        item = {
            "type": ctype,
            "text": str(text).strip(),
            "scope": scope,
            "origin": str(origin or "planner")[:40],
            "ts": _now(),
        }

        def _constraint(payload: dict) -> dict:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                raise KeyError(f"unknown task: {task_id}")
            rows = record.setdefault("constraints", [])
            next_id = max((int(row.get("id", 0) or 0) for row in rows), default=0) + 1
            item["id"] = next_id
            rows.append(dict(item))
            record["updated"] = _now()
            return dict(item)

        return self._mutate(_constraint)

    def list_constraints(self, task_id: str) -> list[dict]:
        """Return this task's constraints with stable ids, allow before deny."""
        record = self.get(task_id) or {}
        rows = []
        for index, raw in enumerate(record.get("constraints", []) or [], start=1):
            if not isinstance(raw, dict):
                continue
            row = dict(raw)
            row.setdefault("id", index)
            row.setdefault("type", "deny")
            row.setdefault("text", "")
            row.setdefault("scope", "both")
            row.setdefault("origin", "planner")
            rows.append(row)
        return sorted(rows, key=lambda r: (0 if r.get("type") == "allow" else 1, int(r.get("id", 0) or 0)))

    def update_constraint(self, task_id: str, constraint_id: int, ctype: str, text: str) -> dict:
        """Edit one constraint in place; returns the updated row."""
        if ctype not in CONSTRAINT_TYPES:
            raise ValueError(f"type must be one of {CONSTRAINT_TYPES}")
        if not str(text or "").strip():
            raise ValueError("constraint text is required")
        updated: dict = {}

        def _edit(payload: dict) -> dict:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                raise KeyError(f"unknown task: {task_id}")
            rows = record.setdefault("constraints", [])
            for index, row in enumerate(rows, start=1):
                if not isinstance(row, dict):
                    continue
                row_id = int(row.get("id", index) or index)
                if row_id == int(constraint_id):
                    row["id"] = row_id
                    row["type"] = ctype
                    row["text"] = str(text).strip()
                    row.setdefault("scope", "both")
                    row.setdefault("origin", "human")
                    record["updated"] = _now()
                    updated.update(row)
                    return dict(row)
            raise KeyError(f"unknown constraint: {constraint_id}")

        self._mutate(_edit)
        return updated

    def delete_constraint(self, task_id: str, constraint_id: int) -> bool:
        """Delete one task constraint by id."""
        removed = {"ok": False}

        def _delete(payload: dict) -> bool:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                raise KeyError(f"unknown task: {task_id}")
            rows = record.setdefault("constraints", [])
            kept = []
            for index, row in enumerate(rows, start=1):
                if not isinstance(row, dict):
                    continue
                row_id = int(row.get("id", index) or index)
                if row_id == int(constraint_id):
                    removed["ok"] = True
                    continue
                row["id"] = row_id
                kept.append(row)
            record["constraints"] = kept
            if removed["ok"]:
                record["updated"] = _now()
            return bool(removed["ok"])

        self._mutate(_delete)
        return bool(removed["ok"])

    def add_scope(self, task_id: str, kind: str, value: str, reason: str = "") -> dict:
        """Register authorized asset scope like the planner add_task_scope."""
        if not str(kind or "").strip() or not str(value or "").strip():
            raise ValueError("scope kind and value are required")
        item = {"kind": kind.strip(), "value": value.strip(), "reason": reason.strip(), "ts": _now()}

        def _scope(payload: dict) -> dict:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                raise KeyError(f"unknown task: {task_id}")
            rows = record.setdefault("scope", [])
            next_id = max((int(row.get("id", 0) or 0) for row in rows), default=0) + 1
            item["id"] = next_id
            rows.append(dict(item))
            record["updated"] = _now()
            return dict(item)

        return self._mutate(_scope)

    def list_scope(self, task_id: str) -> list[dict]:
        """Return this task's authorized scope rows with stable ids."""
        record = self.get(task_id) or {}
        rows = []
        for index, raw in enumerate(record.get("scope", []) or [], start=1):
            if not isinstance(raw, dict):
                continue
            row = dict(raw)
            row.setdefault("id", index)
            rows.append(row)
        return rows

    def delete_scope(self, task_id: str, scope_id: int) -> bool:
        """Delete one authorized scope row by id."""
        removed = {"ok": False}

        def _delete(payload: dict) -> bool:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                raise KeyError(f"unknown task: {task_id}")
            rows = record.setdefault("scope", [])
            kept = []
            for index, row in enumerate(rows, start=1):
                if not isinstance(row, dict):
                    continue
                row_id = int(row.get("id", index) or index)
                if row_id == int(scope_id):
                    removed["ok"] = True
                    continue
                row["id"] = row_id
                kept.append(row)
            record["scope"] = kept
            if removed["ok"]:
                record["updated"] = _now()
            return bool(removed["ok"])

        self._mutate(_delete)
        return bool(removed["ok"])

    def steer(self, task_id: str, intent_id: int, message: str) -> bool:
        """Attach mid-run correction to a running intent like steer_work."""

        def _steer(payload: dict) -> bool:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                return False
            record.setdefault("steer", {})[str(int(intent_id))] = {"msg": message, "ts": _now()}
            return True

        return bool(self._mutate(_steer))

    def kill(self, task_id: str, intent_id: int) -> bool:
        """Flag a running intent for termination like kill_work."""

        def _kill(payload: dict) -> bool:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                return False
            killed = record.setdefault("killed", [])
            if int(intent_id) not in killed:
                killed.append(int(intent_id))
            return True

        return bool(self._mutate(_kill))

    def steer_for(self, task_id: str, intent_id: int) -> str:
        """Return pending steer message for intent if any."""
        record = self.get(task_id) or {}
        return str((record.get("steer", {}).get(str(int(intent_id)), {}) or {}).get("msg", ""))

    def clear_steer(self, task_id: str, intent_id: int) -> bool:
        """Drop the pending steer message for an intent after delivery."""

        def _clear(payload: dict) -> bool:
            record = payload.get("tasks", {}).get(task_id)
            if record is None:
                return False
            steer = record.get("steer", {}) or {}
            key = str(int(intent_id))
            if key not in steer:
                return False
            steer.pop(key, None)
            return True

        return bool(self._mutate(_clear))

    def killed(self, task_id: str, intent_id: int) -> bool:
        """Report whether intent was flagged for termination."""
        record = self.get(task_id) or {}
        return int(intent_id) in (record.get("killed", []) or [])


class TaskTemplate:
    """Named goal templates like task_templates: list/add/use/remove."""

    def __init__(self) -> None:
        """Bind template table."""
        self._path = _store_path("task_templates.json")

    def _load(self) -> dict:
        """Load template payload."""
        return _load_json(self._path, {"items": []})

    def _normalised(self) -> dict:
        """Return template payload with stable numeric ids for every row."""
        payload = self._load()
        items = []
        next_id = 1
        for raw in payload.get("items", []) or []:
            if not isinstance(raw, dict):
                continue
            item = dict(raw)
            item["id"] = int(item.get("id", 0) or 0) or next_id
            next_id = max(next_id, item["id"] + 1)
            items.append(item)
        return {"items": items}

    def list(self) -> list[dict]:
        """Return all templates with stable ids."""
        return list(self._normalised().get("items", []))

    def add(self, name: str, goal: str, description: str = "") -> dict:
        """Register a template; names are unique (overwrite on clash)."""
        payload = self._normalised()
        clean_name = " ".join(str(name or "").split())[:120]
        if not clean_name:
            raise ValueError("name is required")
        existing = next((i for i in payload["items"] if i.get("name") == clean_name), None)
        item_id = int(existing.get("id", 0)) if existing else max(
            (int(i.get("id", 0) or 0) for i in payload["items"]), default=0
        ) + 1
        items = [i for i in payload["items"] if i.get("name") != clean_name]
        item = {
            "id": item_id,
            "name": clean_name,
            "goal": str(goal or "")[:500],
            "description": str(description or "")[:500],
            "ts": _now(),
        }
        items.append(item)
        payload["items"] = items
        _save_json(self._path, payload)
        return item

    def update(self, template_id: int | str, values: dict) -> dict:
        """Update one template by numeric id or legacy name."""
        payload = self._normalised()
        found: dict | None = None
        for item in payload["items"]:
            if str(item.get("id")) == str(template_id) or item.get("name") == str(template_id):
                found = item
                break
        if found is None:
            raise KeyError(f"unknown template: {template_id}")
        if "name" in values:
            name = " ".join(str(values.get("name") or "").split())[:120]
            if not name:
                raise ValueError("name is required")
            if any(i is not found and i.get("name") == name for i in payload["items"]):
                raise ValueError("template name already exists")
            found["name"] = name
        if "goal" in values:
            found["goal"] = str(values.get("goal") or "")[:500]
        if "description" in values:
            found["description"] = str(values.get("description") or "")[:500]
        found["ts"] = _now()
        _save_json(self._path, payload)
        return dict(found)

    def remove(self, name: str) -> bool:
        """Delete a template by name or numeric id."""
        payload = self._normalised()
        before = len(payload.get("items", []))
        key = str(name)
        payload["items"] = [
            i for i in payload["items"] if i.get("name") != key and str(i.get("id")) != key
        ]
        if len(payload["items"]) != before:
            _save_json(self._path, payload)
            return True
        return False

    def get(self, name: str) -> dict | None:
        """Return one template by name/id or None."""
        key = str(name)
        for item in self.list():
            if item.get("name") == key or str(item.get("id")) == key:
                return item
        return None


class TaskCategory:
    """Per-task labels like task_categories: set/list."""

    def __init__(self, store=None) -> None:
        """Bind optional task store."""
        self._store = store
        self._path = _store_path("task_categories.json")

    def _load_named(self) -> dict:
        """Return payload with named categories normalised (ids + map)."""
        payload = _load_json(self._path, {"map": {}, "items": []})
        mapping = payload.get("map") if isinstance(payload.get("map"), dict) else {}
        items = []
        next_id = 1
        for raw in payload.get("items", []) or []:
            if not isinstance(raw, dict):
                continue
            item = dict(raw)
            item["id"] = int(item.get("id", 0) or 0) or next_id
            next_id = max(next_id, item["id"] + 1)
            item["name"] = str(item.get("name", ""))[:80]
            if item["name"]:
                items.append(item)
        by_name = {i["name"]: i for i in items}
        for _task_id, label in list(mapping.items()):
            name = str(label or "")[:80]
            if name and name not in by_name:
                items.append({"id": next_id, "name": name, "ts": _now()})
                by_name[name] = items[-1]
                next_id += 1
        return {"map": dict(mapping), "items": items}

    def named(self) -> list[dict]:
        """Return named category rows with ids and task counts."""
        payload = self._load_named()
        counts = {}
        for label in payload["map"].values():
            counts[str(label)] = counts.get(str(label), 0) + 1
        return [dict(item, task_count=counts.get(item["name"], 0)) for item in payload["items"]]

    def create(self, name: str) -> dict:
        """Create a named task category."""
        clean = " ".join(str(name or "").split())[:80]
        if not clean:
            raise ValueError("category name is required")
        payload = self._load_named()
        if any(item.get("name") == clean for item in payload["items"]):
            raise ValueError("category name already exists")
        item = {"id": max((int(i.get("id", 0) or 0) for i in payload["items"]), default=0) + 1, "name": clean, "ts": _now()}
        payload["items"].append(item)
        _save_json(self._path, payload)
        return dict(item, task_count=0)

    def rename(self, category_id: int, name: str) -> dict:
        """Rename a named category and relabel its tasks."""
        clean = " ".join(str(name or "").split())[:80]
        if not clean:
            raise ValueError("category name is required")
        payload = self._load_named()
        target = next((i for i in payload["items"] if int(i.get("id", 0)) == int(category_id)), None)
        if target is None:
            raise KeyError(f"unknown category: {category_id}")
        if any(i is not target and i.get("name") == clean for i in payload["items"]):
            raise ValueError("category name already exists")
        old = target["name"]
        target["name"] = clean
        payload["map"] = {k: (clean if str(v) == old else v) for k, v in payload["map"].items()}
        _save_json(self._path, payload)
        return dict(target)

    def delete(self, category_id: int) -> bool:
        """Delete a named category, clearing task labels that used it."""
        payload = self._load_named()
        target = next((i for i in payload["items"] if int(i.get("id", 0)) == int(category_id)), None)
        if target is None:
            return False
        name = target["name"]
        payload["items"] = [i for i in payload["items"] if i is not target]
        payload["map"] = {k: v for k, v in payload["map"].items() if str(v) != name}
        _save_json(self._path, payload)
        return True

    def set(self, task_id: str, category: str) -> dict:
        """Label a task; returns the mapping."""
        clean = str(category or "")[:80]
        payload = self._load_named()
        if clean:
            existing = next((i for i in payload["items"] if i.get("name") == clean), None)
            if existing is None:
                item = {
                    "id": max((int(i.get("id", 0) or 0) for i in payload["items"]), default=0) + 1,
                    "name": clean,
                    "ts": _now(),
                }
                payload["items"].append(item)
            payload["map"][task_id] = clean
        else:
            payload["map"].pop(task_id, None)
        _save_json(self._path, payload)
        return {"task_id": task_id, "category": clean}

    def batch(self, task_ids: list[str], category: str) -> list[dict]:
        """Assign or clear one category for many tasks."""
        clean = str(category or "")[:80]
        return [self.set(str(task_id), clean) for task_id in task_ids if str(task_id or "").strip()]

    def get(self, task_id: str) -> str:
        """Return the category for a task or empty string."""
        return str(_load_json(self._path, {"map": {}}).get("map", {}).get(task_id, ""))

    def list(self, category: str = "") -> list[dict]:
        """Return task->category rows, optionally filtered."""
        rows = [{"task_id": k, "category": v} for k, v in _load_json(self._path, {"map": {}}).get("map", {}).items()]
        if category:
            rows = [r for r in rows if r["category"] == category]
        return sorted(rows, key=lambda r: r["task_id"])


class CompanyScope:
    """Company asset-range registry like db/companies + company_scope."""

    def __init__(self) -> None:
        """Load company table."""
        self._path = _store_path("companies.json")

    def _load(self) -> dict:
        """Load company payload."""
        return _load_json(self._path, {"seq": 0, "items": []})

    def add(self, name: str, scope: str = "") -> dict:
        """Register a company with an optional scope pattern."""
        clean = str(name or "").strip()[:200]
        if not clean:
            raise ValueError("company name is required")
        payload = self._load()
        payload["seq"] = int(payload.get("seq", 0)) + 1
        item = {
            "id": payload["seq"],
            "name": clean,
            "scope": (scope or "")[:300],
            "scopes": [str(scope)[:300]] if str(scope or "").strip() else [],
            "ts": _now(),
        }
        payload.setdefault("items", []).append(item)
        _save_json(self._path, payload)
        return item

    def list(self) -> list[dict]:
        """Return companies with asset counts."""
        return list(self._load().get("items", []))

    def get(self, company_id: int) -> dict | None:
        """Return one company by id or None."""
        return next((c for c in self.list() if int(c.get("id", 0) or 0) == int(company_id)), None)

    def update(self, company_id: int, values: dict) -> dict:
        """Update one company's name and/or scope."""
        payload = self._load()
        for item in payload.get("items", []):
            if int(item.get("id", 0) or 0) != int(company_id):
                continue
            if "name" in values:
                name = str(values.get("name") or "").strip()[:200]
                if not name:
                    raise ValueError("company name is required")
                item["name"] = name
            if "scope" in values:
                item["scope"] = str(values.get("scope") or "")[:300]
                item["scopes"] = [item["scope"]] if item["scope"] else []
            if "scopes" in values and isinstance(values.get("scopes"), list):
                scopes = [str(s).strip()[:300] for s in values["scopes"] if str(s).strip()]
                item["scopes"] = scopes
                item["scope"] = scopes[0] if scopes else ""
            item["updated"] = _now()
            _save_json(self._path, payload)
            return dict(item)
        raise KeyError(f"unknown company: {company_id}")

    def delete(self, company_id: int) -> bool:
        """Delete one company by id."""
        payload = self._load()
        before = len(payload.get("items", []))
        payload["items"] = [c for c in payload.get("items", []) if int(c.get("id", 0) or 0) != int(company_id)]
        if len(payload["items"]) == before:
            return False
        _save_json(self._path, payload)
        return True

    def add_scope(self, company_id: int, value: str) -> dict:
        """Append one scope pattern to a company."""
        payload = self._load()
        clean = str(value or "").strip()[:300]
        if not clean:
            raise ValueError("scope value is required")
        for item in payload.get("items", []):
            if int(item.get("id", 0) or 0) != int(company_id):
                continue
            scopes = list(item.get("scopes") or ([item.get("scope")] if item.get("scope") else []))
            if clean not in scopes:
                scopes.append(clean)
            item["scopes"] = scopes
            item["scope"] = scopes[0] if scopes else ""
            item["updated"] = _now()
            _save_json(self._path, payload)
            return dict(item)
        raise KeyError(f"unknown company: {company_id}")

    def match(self, value: str) -> list[dict]:
        """Return companies whose scope substring hits the value."""
        lowered = (value or "").lower()
        out = []
        for company in self.list():
            patterns = list(company.get("scopes") or ([company.get("scope")] if company.get("scope") else []))
            if any(str(p).lower() in lowered for p in patterns if str(p).strip()):
                out.append(company)
        return out


class ToolCatalog:
    """Per-agent tool bindings like agent/toolcatalog (DB-overridable)."""

    def __init__(self) -> None:
        """Load binding table."""
        self._path = _store_path("tool_catalog.json")

    def _load(self) -> dict:
        """Load catalog payload."""
        return _load_json(
            self._path,
            {
                "bindings": {
                    "planner": ["graph", "facts", "findings", "node", "intent", "goal"],
                    "worker": ["bash", "fact", "finding", "trace", "node"],
                    "reporter": ["finding", "traffic", "evidence"],
                }
            },
        )

    def bindings(self, agent: str = "") -> dict:
        """Return bindings for one agent or the whole table."""
        table = self._load().get("bindings", {})
        return {agent: table.get(agent, [])} if agent else dict(table)

    def bind(self, agent: str, tool: str) -> list[str]:
        """Opt a tool into an agent lane."""
        payload = self._load()
        tools = payload.setdefault("bindings", {}).setdefault(agent, [])
        if tool not in tools:
            tools.append(tool)
        _save_json(self._path, payload)
        return list(tools)

    def unbind(self, agent: str, tool: str) -> list[str]:
        """Remove a tool from an agent lane."""
        payload = self._load()
        tools = payload.setdefault("bindings", {}).setdefault(agent, [])
        if tool in tools:
            tools.remove(tool)
        _save_json(self._path, payload)
        return list(tools)


class InterceptQueue:
    """Pending ask-queue with decide + timeout, priority ordered."""

    _EVENTS: dict[str, threading.Event] = {}
    _EVENTS_LOCK = threading.Lock()

    @classmethod
    def _event_for(cls, path: str, item_id: int) -> threading.Event:
        """Process-wide decision event for one pending intercept row.

        Approvals may be decided from a different queue instance (the
        operator command or the monitor TUI) than the worker thread that
        waits; keying by store path plus row id lets both sides meet on
        the same event.
        """
        key = f"{path}:{int(item_id)}"
        with cls._EVENTS_LOCK:
            event = cls._EVENTS.get(key)
            if event is None:
                event = threading.Event()
                cls._EVENTS[key] = event
            return event

    @classmethod
    def _drop_event(cls, path: str, item_id: int) -> None:
        """Forget a settled row's wake-up event."""
        with cls._EVENTS_LOCK:
            cls._EVENTS.pop(f"{path}:{int(item_id)}", None)

    def __init__(self, task_id: str = "") -> None:
        """Bind queue to task."""
        self.task_id = task_id
        suffix = f"_{task_id}" if task_id else ""
        self._path = _store_path(f"intercept{suffix}.json")

    def _load(self) -> dict:
        """Load queue payload."""
        return _load_json(self._path, {"seq": 0, "items": []})

    def _save(self, payload: dict) -> None:
        """Persist queue payload."""
        _save_json(self._path, payload)

    def request(self, tool: str, command: str, reason: str = "", tool_use_id: str = "") -> dict:
        """Enqueue one ask decision and return pending entry."""
        item: dict = {"id": 0}

        def _enqueue(payload: dict) -> None:
            seq = int(payload.get("seq", 0)) + 1
            payload["seq"] = seq
            item.update(
                {
                    "id": seq,
                    "tool": tool,
                    "command": command[:2000],
                    "reason": reason[:500],
                    "state": "pending",
                    "ts": _now(),
                    "tool_use_id": str(tool_use_id or "")[:32],
                }
            )
            payload.setdefault("items", []).append(dict(item))

        _update_json(self._path, _enqueue, {"seq": 0, "items": []})
        return item

    def pending(self) -> list[dict]:
        """Return pending entries ordered by id."""
        return sorted([i for i in self._load().get("items", []) if i.get("state") == "pending"], key=lambda i: i["id"])

    def history(self, page: int = 1, per_page: int = 20, states: list[str] | None = None, query: str = "") -> dict:
        """Paginated intercept history; pending stays fully visible.

        Pending requests are never hidden by history pagination: the
        response always carries the full pending list alongside the
        requested history page (lazy 0.3.12 #133 parity). History rows
        filter by decision state and keyword (lazy #139 parity).

        Args:
            page: 1-based history page number.
            per_page: History rows per page (1..100).
            states: Decision states to keep (empty means all).
            query: Keyword over tool/command/reason/tool_use_id.

        Returns:
            Dict with history items, total, page, per_page, has_more
            plus the complete pending list and its count.
        """
        payload = self._load()
        items = list(payload.get("items", []))
        pending = sorted([i for i in items if i.get("state") == "pending"], key=lambda i: i["id"])
        wanted = {s.strip() for s in (states or []) if s.strip()}
        history = [i for i in items if i.get("state") != "pending"]
        if wanted:
            history = [i for i in history if str(i.get("state", "")) in wanted]
        needle = (query or "").strip().lower()
        if needle:
            scored = []
            for item in history:
                hay = (
                    f"{item.get('tool', '')} {item.get('command', '')} "
                    f"{item.get('reason', '')} {item.get('tool_use_id', '')}"
                ).lower()
                if needle in hay:
                    scored.append(item)
            history = scored
        history.sort(key=lambda i: int(i.get("id", 0)), reverse=True)
        total = len(history)
        per_page = max(1, min(100, int(per_page or 20)))
        page = max(1, int(page or 1))
        start = (page - 1) * per_page
        window = history[start : start + per_page]
        return {
            "items": window,
            "total": total,
            "page": page,
            "per_page": per_page,
            "has_more": start + per_page < total,
            "pending": pending,
            "pending_count": len(pending),
        }

    def decide(self, item_id: int, verdict: str, decided_by: str = "operator") -> bool:
        """Approve or deny one pending entry and wake its waiter.

        Args:
            item_id: Pending row id.
            verdict: ``approved`` or ``denied``.
            decided_by: Actor recorded on the row (``operator`` or ``turbo``).

        Returns:
            True when a pending row flipped.
        """
        if verdict not in ("approved", "denied"):
            raise ValueError("verdict must be approved|denied")
        decided = {"ok": False}

        def _flip(payload: dict) -> None:
            for item in payload.get("items", []):
                if int(item.get("id", 0)) == int(item_id) and item.get("state") == "pending":
                    item["state"] = verdict
                    item["decided"] = _now()
                    item["decided_by"] = str(decided_by or "operator")
                    decided["ok"] = True
                    return

        _update_json(self._path, _flip, {"seq": 0, "items": []})
        if decided["ok"]:
            self._event_for(str(self._path), item_id).set()
        return decided["ok"]

    def wait(self, item_id: int, timeout_sec: float = INTERCEPT_TIMEOUT_SEC, turbo=None) -> str:
        """Block until decided or timeout; timeout denies safely.

        In-process decisions wake the waiter immediately through the
        shared event registry; a 0.2 s file poll stays as the fallback
        for decisions made by another process (monitor TUI, second
        shell), which cannot signal this process's events.

        Args:
            item_id: Pending row id.
            timeout_sec: Seconds to wait before the queue times out.
            turbo: Optional predicate read live on every poll; while it
                returns True the pending row is approved as ``turbo``,
                exactly like an operator approval.

        Returns:
            The final state (``approved`` or ``denied``).
        """
        event = self._event_for(str(self._path), item_id)
        deadline = _now() + max(0.0, float(timeout_sec))
        while _now() < deadline:
            for item in self._load().get("items", []):
                if int(item.get("id", 0)) == int(item_id):
                    if item.get("state") in ("approved", "denied"):
                        self._drop_event(str(self._path), item_id)
                        return str(item["state"])
            if turbo is not None and turbo():
                self.decide(item_id, "approved", decided_by="turbo")
            event.wait(timeout=min(0.2, max(0.0, deadline - _now())))
        payload = self._load()

        def _expire(current: dict) -> None:
            for item in current.get("items", []):
                if int(item.get("id", 0)) == int(item_id) and item.get("state") == "pending":
                    item["state"] = "denied"
                    item["decided"] = _now()
                    item["reason"] = (item.get("reason", "") + " [timeout->deny]")[:500]
                    break

        persisted = _update_json(self._path, _expire, {"seq": 0, "items": []})
        self._drop_event(str(self._path), item_id)
        for item in persisted.get("items", []):
            if int(item.get("id", 0)) == int(item_id) and item.get("state") in ("approved", "denied"):
                return str(item["state"])
        return "denied"


class Notifier:
    """Finding event fan-out like notify/ (log + webhook, stateless)."""

    def __init__(self, store=None) -> None:
        """Bind optional channel config from task store."""
        self._store = store

    def channels(self) -> list[dict]:
        """Return configured channels (empty = log only)."""
        try:
            raw = _load_json(_store_path("notify_channels.json"), {"channels": []})
            return list(raw.get("channels", []))
        except Exception:
            return []

    def add_channel(self, kind: str, target: str, min_severity: str = "", extra: dict | None = None) -> dict:
        """Register a channel: log|webhook|file|slack|email with severity floor.

        Args:
            kind: Channel type.
            target: URL, file path, ``smtp-host:port`` or log label.
            min_severity: Skip events below this severity.
            extra: Optional email/slack fields (to, from_addr, user,
                password, tls).

        Returns:
            Stored channel dict.

        Raises:
            ValueError: Unknown channel kind.
        """
        if kind not in ("log", "webhook", "file", "slack", "email"):
            raise ValueError("kind must be log|webhook|file|slack|email")
        if kind in ("webhook", "slack"):
            try:
                from modules.notify import url_allowed as _allowed

                ok, _reason = _allowed(str(target or ""))
                if not ok:
                    raise ValueError(f"webhook target denied: {_reason}")
            except ValueError:
                raise
            except Exception:
                pass
        if kind == "email":
            _target = str(target or "")
            _host = _target.rpartition(":")[0] or _target
            if not _host or len(_host) > 253 or any(ch.isspace() for ch in _host):
                raise ValueError("invalid smtp target")
        payload = _load_json(_store_path("notify_channels.json"), {"channels": []})
        item = {"kind": kind, "target": target[:500], "min_severity": min_severity or ""}
        for key in ("to", "from_addr", "user", "password", "tls"):
            value = (extra or {}).get(key)
            if value not in (None, ""):
                if key == "password":
                    item[key] = _encrypt_channel_secret(str(value))
                else:
                    item[key] = value
        payload.setdefault("channels", []).append(item)
        _save_json(_store_path("notify_channels.json"), payload)
        return item

    def remove_channel(self, index: int) -> bool:
        """Remove one channel by its 1-based list position."""
        payload = _load_json(_store_path("notify_channels.json"), {"channels": []})
        channels = payload.get("channels", [])
        position = int(index) - 1
        if position < 0 or position >= len(channels):
            return False
        channels.pop(position)
        payload["channels"] = channels
        _save_json(_store_path("notify_channels.json"), payload)
        return True

    @staticmethod
    def _send_email(channel: dict, line: str, event: str) -> bool:
        """Deliver one notification over SMTP; False on missing target."""
        import smtplib
        from email.message import EmailMessage

        to_addr = str(channel.get("to") or "")
        if not to_addr or "@" not in to_addr or len(to_addr) > 320:
            return False
        target = str(channel.get("target", ""))
        host, _, port_text = target.rpartition(":")
        if not host:
            host, port_text = target, "25"
        host = host.strip()
        if not host or len(host) > 253 or any(ch.isspace() for ch in host):
            return False
        try:
            port = int(port_text or 25)
        except ValueError:
            port = 25
        if not 1 <= port <= 65535:
            return False
        message = EmailMessage()
        message["Subject"] = f"[LazyOwn] {event}"
        message["From"] = str(channel.get("from_addr") or channel.get("user") or "lazyown@localhost")
        message["To"] = to_addr
        message.set_content(line)
        with smtplib.SMTP(host, port, timeout=10) as smtp:
            if channel.get("tls", True):
                try:
                    smtp.starttls(context=ssl.create_default_context())
                except (smtplib.SMTPException, ssl.SSLError, OSError) as exc:
                    # Fail closed: sending operator notifications over a
                    # connection a MITM downgraded to plaintext would leak
                    # the channel credentials and the alert contents.
                    logging.getLogger("modules.lazy_loop").warning(
                        "STARTTLS upgrade failed for SMTP channel %s: %s; message not sent",
                        host,
                        exc,
                    )
                    return False
            user = str(channel.get("user") or "")
            if user:
                smtp.login(user, _decrypt_channel_secret(str(channel.get("password") or "")))
            smtp.send_message(message)
        return True

    def emit(self, task_id: str, event: str, data: dict) -> int:
        """Fan out finding/status/task events; returns deliveries.

        Channels: log (always), webhook, slack (text payload), file and
        email (SMTP with optional STARTTLS/login).
        """
        sev = str((data or {}).get("severity", "") or "")
        try:
            from modules.notify import mask_secrets as _mask

            safe_data = {k: (_mask(str(v)) if isinstance(v, str) else v) for k, v in (data or {}).items()}
        except Exception:
            safe_data = dict(data or {})
        line = json.dumps({"ts": _now(), "task": task_id, "event": event, **safe_data}, ensure_ascii=False)
        notify_path = _store_path("notify.log")
        with notify_path.open("a") as handle:
            handle.write(line + "\n")
        _restrict_file(notify_path)
        delivered = 0
        for channel in self.channels():
            floor = str(channel.get("min_severity", "") or "")
            if floor and SEV_RANK.get(sev, 5) > SEV_RANK.get(floor, 5):
                continue
            kind = channel.get("kind")
            try:
                if kind in ("webhook", "slack") and channel.get("target"):
                    try:
                        from modules import notify as _notify

                        ok, _reason = _notify.url_allowed(str(channel["target"]))
                    except Exception:
                        ok, _reason = True, "ok"
                    if not ok:
                        continue
                    payload = json.dumps({"text": line}).encode() if kind == "slack" else line.encode()
                    try:
                        _notify.post_url_validated(str(channel["target"]), payload, timeout=8)
                    except ValueError:
                        continue
                elif kind == "email":
                    if not self._send_email(channel, line, event):
                        continue
                elif kind == "file" and channel.get("target"):
                    dest = Path(str(channel["target"]))
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with dest.open("a") as handle:
                        handle.write(line + "\n")
                delivered += 1
            except Exception:
                continue
        try:
            from modules import notification_hub

            title = str(safe_data.get("name") or safe_data.get("title") or f"{event} {safe_data.get('status', '')}".strip())
            body = json.dumps({"task": task_id, **safe_data}, ensure_ascii=False)
            finding_id = str(safe_data.get("finding_id") or "")
            asset_ids = [str(item) for item in (safe_data.get("asset_ids") or []) if str(item).strip()]
            notification_hub.dispatch_event(
                str(event),
                title or str(event),
                body,
                severity=sev or "info",
                finding_id=finding_id,
                task_id=str(task_id or ""),
                asset_ids=asset_ids,
            )
        except Exception:
            pass
        return delivered

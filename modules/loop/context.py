"""Explicit composition boundary for loop subsystems.

``LoopContext`` carries the task identity and the ports a loop component needs
without resolving module globals inside hot paths. The legacy host adapter
keeps existing monkeypatch seams working during the module-by-module
migration away from the legacy host helper; new code should depend on the explicit
methods instead of the fallback attribute lookup.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from modules.loop import paths


@dataclass(frozen=True)
class LoopPorts:
    """Callable ports supplied by the runtime composition root.

    Attributes:
        store_path: Resolve one filename inside the loop store directory.
        load_json: Load a JSON mapping fail-soft.
        save_json: Persist a JSON mapping atomically.
        read_jsonl: Read recent JSONL rows from a store file.
        append_jsonl: Append JSONL rows to a store file.
        now: Return current epoch seconds.
        local_llm_gate: Return the shared cross-process local model gate.
        activity_log: Build an activity log for one task.
        task_store: Build the shared task store.
    """

    store_path: Callable[[str], Path] = paths.store_path
    load_json: Callable[[Path, dict], dict] = paths.load_json
    save_json: Callable[[Path, dict], None] = paths.save_json
    read_jsonl: Callable[[Path, int], list[dict[str, Any]]] = lambda path, limit: []
    append_jsonl: Callable[[Path, list[dict[str, Any]]], None] = lambda path, rows: None
    now: Callable[[], float] = time.time
    local_llm_gate: Callable[[], Any] | None = None
    activity_log: Callable[[str], Any] | None = None
    task_store: Callable[[], Any] | None = None


class LoopContext:
    """Task-scoped collaborator bundle with a legacy host adapter.

    Args:
        task_id: Task identifier, empty for process-level calls.
        ports: Optional explicit port bundle; defaults to filesystem ports.
        host: Optional legacy host module/object used as an attribute fallback
            while callers migrate to explicit ports.
    """

    def __init__(
        self,
        task_id: str = "",
        ports: LoopPorts | None = None,
        host: Any = None,
    ) -> None:
        """Store the task identity, ports and optional legacy host."""
        self.task_id = str(task_id or "")
        self.ports = ports or LoopPorts()
        self._host = host

    @classmethod
    def for_task(cls, task_id: str, ports: LoopPorts | None = None) -> LoopContext:
        """Return a loop context bound to one task."""
        return cls(task_id=str(task_id or ""), ports=ports)

    @classmethod
    def for_host(cls, host: Any = None, task_id: str = "") -> LoopContext:
        """Return a context with a legacy host fallback for migration seams."""
        return cls(task_id=str(task_id or ""), host=host)

    def store_path(self, name: str) -> Path:
        """Resolve one store filename through the configured port."""
        return self.ports.store_path(name)

    def load_json(self, path: Path, default: dict) -> dict:
        """Load one JSON mapping through the configured port."""
        return self.ports.load_json(path, default)

    def save_json(self, path: Path, payload: dict) -> None:
        """Persist one JSON mapping through the configured port."""
        self.ports.save_json(path, payload)

    def read_jsonl(self, path: Path, limit: int) -> list[dict[str, Any]]:
        """Read recent JSONL rows through the configured port."""
        return self.ports.read_jsonl(path, limit)

    def append_jsonl(self, path: Path, rows: list[dict[str, Any]]) -> None:
        """Append JSONL rows through the configured port."""
        self.ports.append_jsonl(path, rows)

    def now(self) -> float:
        """Return the current epoch clock value."""
        return float(self.ports.now())

    def local_llm_gate(self) -> Any:
        """Return the shared local model gate when configured."""
        if self.ports.local_llm_gate is not None:
            return self.ports.local_llm_gate()
        return self._legacy_attr("_local_llm_gate")()

    def activity_log(self, task_id: str = "") -> Any:
        """Return an activity log for the bound or supplied task."""
        if self.ports.activity_log is not None:
            return self.ports.activity_log(str(task_id or self.task_id))
        return self._legacy_attr("ActivityLog")(str(task_id or self.task_id))

    def task_store(self) -> Any:
        """Return the shared task store."""
        if self.ports.task_store is not None:
            return self.ports.task_store()
        return self._legacy_attr("TaskStore")()

    def _legacy_host(self) -> Any:
        if self._host is None:
            from modules import lazy_loop

            self._host = lazy_loop
        return self._host

    def _legacy_attr(self, name: str) -> Any:
        return getattr(self._legacy_host(), name)

    def __getattr__(self, name: str) -> Any:
        """Delegate unknown attributes to the legacy host adapter."""
        if name.startswith("__"):
            raise AttributeError(name)
        return self._legacy_attr(name)


class LoopRuntime:
    """Composition root for building task contexts and runtime state."""

    @staticmethod
    def context(task_id: str = "") -> LoopContext:
        """Return a task context bound to the active legacy host seams."""
        return LoopContext.for_host(task_id=task_id)

    @staticmethod
    def for_host(host: Any = None, task_id: str = "") -> LoopContext:
        """Return a legacy-host-backed context."""
        return LoopContext.for_host(host=host, task_id=task_id)

    @staticmethod
    def deep_get(mapping: Mapping[str, Any], dotted: str, default: Any = None) -> Any:
        """Read a dotted key from a nested mapping without raising."""
        current: Any = mapping
        for part in str(dotted or "").split("."):
            if not isinstance(current, Mapping) or part not in current:
                return default
            current = current[part]
        return current

    @staticmethod
    def dump(payload: Any) -> str:
        """Return deterministic compact JSON for diagnostics."""
        return json.dumps(payload, default=str, sort_keys=True)


__all__ = ["LoopContext", "LoopPorts", "LoopRuntime"]

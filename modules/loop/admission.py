"""FIFO admission control with a durable queue stamp.

The engine's cap decides whether a task runs now or waits. The queue order is
FIFO by the time a task was first queued, so a reconciliation pass after a
restart never reorders work. The controller is pure; the store remains the
durable record.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class AdmissionController:
    """Concurrency cap and FIFO queue view.

    Attributes:
        cap: Maximum running tasks; ``0`` disables admission control.
        queue: ``task_id -> queued_at_ns`` for tasks waiting for a slot.
    """

    cap: int = 0
    queue: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.cap = max(0, int(self.cap or 0))

    def decide(self, task_id: str, active: int, now_ns: int | None = None) -> dict:
        """Decide whether a task runs now or is queued.

        Args:
            task_id: Task requesting a slot.
            active: Number of other running tasks.
            now_ns: Queue timestamp in nanoseconds; defaults to now.

        Returns:
            ``{"admitted": bool, "queued": bool, "active": int, "cap": int}``.
        """
        active = max(0, int(active or 0))
        if self.cap <= 0 or active < self.cap:
            self.queue.pop(str(task_id), None)
            return {"admitted": True, "queued": False, "active": active, "cap": self.cap}
        self.queue.setdefault(str(task_id), int(now_ns if now_ns is not None else time.time_ns()))
        return {"admitted": False, "queued": True, "active": active, "cap": self.cap}

    def next_task(self) -> str | None:
        """Return the oldest queued task without removing it."""
        if not self.queue:
            return None
        return min(self.queue, key=lambda key: (self.queue[key], key))

    def pop(self, task_id: str) -> bool:
        """Remove a task from the queue.

        Args:
            task_id: Task to remove.

        Returns:
            True when it was queued.
        """
        return self.queue.pop(str(task_id), None) is not None

    def reconcile(self, active_ids: list[str], queued_ids: list[str], now_ns: int | None = None) -> dict:
        """Rebuild the queue from durable task states.

        Args:
            active_ids: Tasks currently running.
            queued_ids: Tasks waiting, in durable order.
            now_ns: Timestamp used for tasks with no prior stamp.

        Returns:
            Counts of ``active`` and ``queued`` after reconciliation.
        """
        active = {str(item) for item in active_ids or []}
        rebuilt: dict[str, int] = {}
        base = int(now_ns if now_ns is not None else time.time_ns())
        for offset, task_id in enumerate(queued_ids or []):
            key = str(task_id)
            if key in active:
                continue
            rebuilt[key] = self.queue.get(key, base + offset)
        self.queue = rebuilt
        return {"active": len(active), "queued": len(self.queue)}

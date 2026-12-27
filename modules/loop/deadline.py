"""Task deadline, settle drain, and terminal first-writer-wins.

The engine distinguishes three moments: normal work, settling (timeout reached,
in-flight workers get a bounded grace period to write back), and terminal (one
state wins and later writers are ignored). Keeping the clock and the guard pure
makes the campaign certainty testable without a live loop.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

TERMINAL_STATES = frozenset({"done", "failed", "timeout", "exhausted", "handoff"})
SETTLE_GRACE_SEC = 90.0


@dataclass
class TaskClock:
    """Wall-clock budget for one task.

    Attributes:
        started_at: Monotonic start time.
        timeout_sec: Budget in seconds; ``0`` disables the clock.
        grace_sec: Grace granted to in-flight workers after expiry.
    """

    started_at: float = field(default_factory=time.monotonic)
    timeout_sec: float = 0.0
    grace_sec: float = SETTLE_GRACE_SEC

    def expired(self, now: float | None = None) -> bool:
        """Return whether the task budget is spent.

        Args:
            now: Monotonic time; defaults to the current clock.

        Returns:
            True when a positive timeout has elapsed.
        """
        if self.timeout_sec <= 0:
            return False
        return (time.monotonic() if now is None else now) - self.started_at >= self.timeout_sec

    def settle_deadline(self) -> float:
        """Return the absolute monotonic time when the drain grace ends."""
        return self.started_at + max(0.0, self.timeout_sec) + max(0.0, self.grace_sec)

    def in_grace(self, now: float | None = None) -> bool:
        """Return whether the task is settling but still inside the grace window."""
        current = time.monotonic() if now is None else now
        return self.expired(current) and current < self.settle_deadline()

    def remaining(self, now: float | None = None) -> float:
        """Return seconds left before expiry (never negative)."""
        if self.timeout_sec <= 0:
            return 0.0
        current = time.monotonic() if now is None else now
        return max(0.0, self.started_at + self.timeout_sec - current)


def clamp_run_budget(store, task_id: str, own_budget_sec: float = 0.0, now: float | None = None) -> dict:
    """Clamp one planner/worker run budget to its task deadline.

    Args:
        store: TaskStore-like object exposing ``get(task_id)``.
        task_id: Task identifier.
        own_budget_sec: Agent's own run budget; ``0`` means unlimited.
        now: Optional epoch clock override for tests.

    Returns:
        Dict with ``effective_sec`` (floored at 1 when a deadline exists),
        ``clamped``, ``timed``, ``remaining_sec``, ``deadline_epoch``,
        ``final`` and ``reason``.
    """
    record = (store.get(task_id) or {}) if store is not None and task_id else {}
    try:
        deadline = float(record.get("deadline", 0.0) or 0.0)
    except (TypeError, ValueError):
        deadline = 0.0
    try:
        own = max(0.0, float(own_budget_sec or 0.0))
    except (TypeError, ValueError):
        own = 0.0
    if deadline <= 0.0:
        return {
            "effective_sec": own,
            "clamped": False,
            "timed": False,
            "remaining_sec": 0.0,
            "deadline_epoch": 0.0,
            "final": bool(record.get("final_round", False)),
            "reason": "",
        }
    current = time.time() if now is None else float(now)
    remaining = max(0.0, deadline - current)
    floor = max(1.0, remaining)
    clamped = own <= 0.0 or floor <= own
    effective = floor if own <= 0.0 else min(own, floor)
    reason = "deadline"
    if record.get("final_round"):
        reason = "final_round"
    elif remaining <= 1.0:
        reason = "expired"
    return {
        "effective_sec": max(1.0, effective),
        "clamped": clamped,
        "timed": True,
        "remaining_sec": remaining,
        "deadline_epoch": deadline,
        "final": bool(record.get("final_round", False)) or remaining <= 1.0,
        "reason": reason,
    }


def clamp_duration(deadline_epoch: float, own_budget_sec: float = 0.0, now: float | None = None) -> tuple[float, bool]:
    """Pure deadline clamp returning ``(effective_sec, clamped)``."""
    try:
        deadline = float(deadline_epoch or 0.0)
        own = max(0.0, float(own_budget_sec or 0.0))
    except (TypeError, ValueError):
        return 0.0, False
    if deadline <= 0.0:
        return own, False
    current = time.time() if now is None else float(now)
    remaining = max(1.0, deadline - current)
    clamped = own <= 0.0 or remaining <= own
    return (remaining if own <= 0.0 else min(own, remaining)), clamped


def first_terminal(current: str, proposed: str) -> str:
    """Apply first-writer-wins to a task state.

    Args:
        current: Current persisted status.
        proposed: Status another path wants to write.

    Returns:
        The existing terminal state when one is already set; otherwise
        ``proposed``.
    """
    if str(current or "").strip().lower() in TERMINAL_STATES:
        return str(current)
    return str(proposed or "")


def is_terminal(status: str) -> bool:
    """Return whether a task status is terminal."""
    return str(status or "").strip().lower() in TERMINAL_STATES


def settle_plan(inflight: int, grace_sec: float = SETTLE_GRACE_SEC) -> dict:
    """Describe the settle drain for a timeout.

    Args:
        inflight: Number of workers still running.
        grace_sec: Drain grace.

    Returns:
        ``{"action": "drain"|"hard_cancel", "grace_sec", "inflight"}``.
    """
    return {
        "action": "drain" if int(inflight or 0) > 0 else "hard_cancel",
        "grace_sec": max(0.0, float(grace_sec or 0.0)),
        "inflight": max(0, int(inflight or 0)),
    }


def final_directive() -> str:
    """Return the planner directive for the final round before settle."""
    return (
        "FINAL ROUND: the task budget is exhausted. Do not emit new intents. "
        "Judge every goal against existing evidence and call prove_goal for each "
        "goal that the graph already proves. Return no new direction."
    )

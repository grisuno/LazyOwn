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

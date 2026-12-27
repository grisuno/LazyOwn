"""In-process priority scheduler for local llama.cpp slots.

The cross-process ``LocalLlmGate`` enforces the server's ``-np`` slot count;
this scheduler orders requests inside one LazyOwn process so an operator
question and planner decision never queue behind dreamer/batch work. It is
best-effort and never raises through callers except on timeout.
"""

from __future__ import annotations

import contextlib
import threading
import time

PRIORITY_CLASSES: dict[str, int] = {
    "operator": 0,
    "planner": 10,
    "worker": 20,
    "retest": 30,
    "reporter": 40,
    "background": 50,
}
DEFAULT_PRIORITY = PRIORITY_CLASSES["worker"]


def resolve_priority(value: int | str | None) -> int:
    """Return a numeric priority; lower runs first."""
    if isinstance(value, bool) or value is None:
        return DEFAULT_PRIORITY
    if isinstance(value, (int, float)):
        return int(value)
    key = str(value or "").strip().lower()
    return PRIORITY_CLASSES.get(key, DEFAULT_PRIORITY)


class PriorityScheduler:
    """Bounded slots with priority/FIFO ordering and basic counters."""

    def __init__(self, slots: int = 1) -> None:
        self._slots = max(1, int(slots or 1))
        self._condition = threading.Condition()
        self._waiting: list[tuple[int, int, str]] = []
        self._inflight = 0
        self._sequence = 0
        self._stats = {"acquired": 0, "wait_ms": 0, "max_waiting": 0}

    @property
    def slots(self) -> int:
        """Return configured parallel slot count."""
        return self._slots

    def set_slots(self, slots: int) -> None:
        """Update slot capacity and wake waiters when it grows."""
        with self._condition:
            self._slots = max(1, int(slots or 1))
            self._condition.notify_all()

    def stats(self) -> dict:
        """Return scheduler counters."""
        with self._condition:
            return {
                "slots": self._slots,
                "inflight": self._inflight,
                "waiting": len(self._waiting),
                **self._stats,
            }

    def reset_stats(self) -> None:
        """Reset counters without dropping waiters."""
        with self._condition:
            self._stats = {"acquired": 0, "wait_ms": 0, "max_waiting": 0}

    @contextlib.contextmanager
    def acquire(self, priority: int | str | None = None, timeout: float = 300.0, label: str = ""):
        """Hold one slot ordered by priority then arrival.

        Args:
            priority: Numeric or named priority class.
            timeout: Maximum seconds to wait.
            label: Optional debug label.

        Raises:
            TimeoutError: No slot became free before the deadline.
        """
        rank = resolve_priority(priority)
        started = time.monotonic()
        with self._condition:
            self._sequence += 1
            ticket = (rank, self._sequence, str(label or ""))
            self._waiting.append(ticket)
            self._waiting.sort(key=lambda item: (item[0], item[1]))
            self._stats["max_waiting"] = max(self._stats["max_waiting"], len(self._waiting))
            deadline = started + max(0.0, float(timeout or 0.0))
            try:
                while self._inflight >= self._slots or not self._waiting or self._waiting[0][:2] != ticket[:2]:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("local LLM scheduler slots busy")
                    self._condition.wait(remaining)
                self._waiting.remove(ticket)
                self._inflight += 1
                waited_ms = int((time.monotonic() - started) * 1000)
                self._stats["acquired"] += 1
                self._stats["wait_ms"] += waited_ms
            except Exception:
                if ticket in self._waiting:
                    self._waiting.remove(ticket)
                self._condition.notify_all()
                raise
        try:
            yield rank
        finally:
            with self._condition:
                self._inflight = max(0, self._inflight - 1)
                self._condition.notify_all()


_SCHEDULER: PriorityScheduler | None = None
_SCHEDULERS_BY_SCOPE: dict[str, PriorityScheduler] = {}
_LOCK = threading.Lock()


def _profile_slots() -> int:
    """Return the configured local profile slot count."""
    try:
        from modules.local_llm_profile import resolve

        profile = resolve()
        return max(1, min(profile.slots, profile.parallel_requests))
    except Exception:
        return 1


def shared_scheduler(scope: str = "", slots: int | None = None) -> PriorityScheduler:
    """Return a scheduler, optionally scoped to one llama.cpp server.

    Args:
        scope: Normalized server URL; empty returns the legacy process-wide
            scheduler used by dashboards and older callers.
        slots: Explicit capacity for the scoped scheduler; defaults to the
            local profile slot count.

    Returns:
        Shared :class:`PriorityScheduler` for that scope.
    """
    global _SCHEDULER
    key = str(scope or "").strip().rstrip("/")
    with _LOCK:
        if key:
            scheduler = _SCHEDULERS_BY_SCOPE.get(key)
            count = max(1, int(slots or _profile_slots()))
            if scheduler is None:
                scheduler = PriorityScheduler(slots=count)
                _SCHEDULERS_BY_SCOPE[key] = scheduler
            elif scheduler.slots != count:
                scheduler.set_slots(count)
            return scheduler
        if _SCHEDULER is None:
            _SCHEDULER = PriorityScheduler(slots=max(1, int(slots or _profile_slots())))
        return _SCHEDULER


def reset_scheduler(scheduler: PriorityScheduler | None = None) -> None:
    """Replace the shared scheduler (test seam)."""
    global _SCHEDULER
    with _LOCK:
        _SCHEDULER = scheduler
        _SCHEDULERS_BY_SCOPE.clear()


def summary() -> dict:
    """Return scheduler stats and priority class table."""
    return {"priority_classes": dict(PRIORITY_CLASSES), **shared_scheduler().stats()}


__all__ = [
    "DEFAULT_PRIORITY",
    "PRIORITY_CLASSES",
    "PriorityScheduler",
    "reset_scheduler",
    "resolve_priority",
    "shared_scheduler",
    "summary",
]

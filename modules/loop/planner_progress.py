"""Durable planner progress state with bounded backoff and attention states.

Ports the ARTEX planning-progress state (ouroboros take): an empty planner
round is not silently forgotten. It is recorded as ``stalled`` or
``needs_attention`` with a reason, failure count and next retry time; input
that changes the graph or an operator reset clears it.
"""

from __future__ import annotations

import time
from typing import Any

from modules.loop import paths

STATES = ("idle", "running", "active", "retrying", "stalled", "needs_attention")
TERMINAL_ATTENTION = frozenset({"needs_attention"})
DEFAULT_BACKOFF_SEC = 30.0
MAX_FAILURES = 5


def _path(task_id: str):
    return paths.store_path(f"planning_progress_{str(task_id or '').strip()}.json")


def _empty(task_id: str) -> dict[str, Any]:
    return {
        "task_id": str(task_id or ""),
        "state": "idle",
        "reason": "",
        "failures": 0,
        "rounds": 0,
        "updated_at": 0.0,
        "next_check_at": 0.0,
    }


def load(task_id: str) -> dict[str, Any]:
    """Read persisted planning progress for one task."""
    try:
        raw = paths.load_json(_path(task_id), _empty(task_id))
    except Exception:
        return _empty(task_id)
    state = _empty(task_id)
    if isinstance(raw, dict):
        state.update(raw)
    return state


def save(task_id: str, state: dict[str, Any]) -> dict[str, Any]:
    """Persist planning progress atomically and return the stored mapping."""
    payload = _empty(task_id)
    payload.update({key: value for key, value in dict(state or {}).items() if key in payload})
    payload["updated_at"] = time.time()
    try:
        paths.save_json(_path(task_id), payload)
    except Exception:
        pass
    return payload


def record(
    task_id: str,
    state: str,
    reason: str = "",
    *,
    failures: int | None = None,
    next_check_at: float | None = None,
    round_completed: bool = False,
) -> dict[str, Any]:
    """Update one planning-progress transition.

    Args:
        task_id: Loop task id.
        state: One of :data:`STATES`.
        reason: Short operator/model facing explanation.
        failures: Consecutive failure count; preserved/incremented when None.
        next_check_at: Epoch seconds for the next planning retry.
        round_completed: Increment the completed-round counter.

    Returns:
        The stored progress mapping.
    """
    current = load(task_id)
    normalized = str(state or "idle").strip().lower()
    if normalized not in STATES:
        normalized = "idle"
    current["state"] = normalized
    current["reason"] = str(reason or "")[:300]
    if failures is not None:
        current["failures"] = max(0, min(MAX_FAILURES, int(failures)))
    elif normalized in ("retrying", "stalled", "needs_attention"):
        current["failures"] = min(MAX_FAILURES, int(current.get("failures", 0) or 0) + 1)
    elif normalized in ("active",):
        current["failures"] = 0
    current["rounds"] = int(current.get("rounds", 0) or 0) + (1 if round_completed else 0)
    if normalized in TERMINAL_ATTENTION:
        current["next_check_at"] = 0.0
    elif next_check_at is not None:
        current["next_check_at"] = max(0.0, float(next_check_at))
    elif normalized in ("retrying", "stalled"):
        current["next_check_at"] = time.time() + DEFAULT_BACKOFF_SEC * max(1, int(current.get("failures", 1) or 1))
    else:
        current["next_check_at"] = 0.0
    return save(task_id, current)


def record_empty_round(task_id: str, reason: str = "no dispatchable work", *, retryable: bool = True) -> dict[str, Any]:
    """Record a planner round that produced no new intent."""
    current = load(task_id)
    failures = min(MAX_FAILURES, int(current.get("failures", 0) or 0) + 1)
    state = "stalled" if retryable and failures < MAX_FAILURES else "needs_attention"
    return record(task_id, state, reason, failures=failures, round_completed=True)


def record_created(task_id: str, count: int = 1) -> dict[str, Any]:
    """Record a planner round that queued intent(s)."""
    reason = f"{int(count)} intent(s) queued"
    return record(task_id, "active", reason, failures=0, round_completed=True)


def reset(task_id: str) -> dict[str, Any]:
    """Clear progress back to idle (operator resume/new input)."""
    return save(task_id, _empty(task_id))


def should_wait(task_id: str, now: float | None = None) -> bool:
    """Return True when the next planning retry is still in the future."""
    current = load(task_id)
    due = float(current.get("next_check_at", 0.0) or 0.0)
    if due <= 0:
        return False
    current_time = time.time() if now is None else float(now)
    return due > current_time


def render(task_id: str) -> str:
    """Render a compact prompt/operator status line, empty when idle."""
    current = load(task_id)
    state = str(current.get("state", "idle"))
    if state in ("idle", "active"):
        return ""
    reason = str(current.get("reason", ""))
    return f"[planning {state}] failures={current.get('failures', 0)} rounds={current.get('rounds', 0)} {reason}"[:400]


__all__ = [
    "DEFAULT_BACKOFF_SEC",
    "MAX_FAILURES",
    "STATES",
    "load",
    "record",
    "record_created",
    "record_empty_round",
    "render",
    "reset",
    "save",
    "should_wait",
]

"""Typed terminal reasons and cancellation causes for loop runs.

The harness never lets a run end with an untyped string. Every terminal event
maps to an intent state, and every cancellation carries a named cause so the
activity trace reports the real initiator instead of an empty reason.
"""

from __future__ import annotations

from enum import StrEnum


class TerminalReason(StrEnum):
    """Why an agent turn ended."""

    COMPLETED = "completed"
    MAX_TURNS = "max_turns"
    TIMEOUT = "timeout"
    MODEL_ERROR = "model_error"
    BLOCKING_LIMIT = "blocking_limit"
    PROMPT_TOO_LONG = "prompt_too_long"
    IMAGE_ERROR = "image_error"
    STOP_HOOK_PREVENTED = "stop_hook_prevented"
    HOOK_STOPPED = "hook_stopped"
    ABORTED_STREAMING = "aborted_streaming"
    ABORTED_TOOLS = "aborted_tools"
    CONTEXT_CANCELED = "context_canceled"


class CancelCause(StrEnum):
    """Named cause attached to a cancelled run context."""

    PAUSED_BY_USER = "paused_by_user"
    PAUSED_BY_ORCHESTRATOR = "paused_by_orchestrator"
    TASK_DELETED = "task_deleted"
    PAUSED_ON_RELOAD = "paused_on_reload"
    GOAL_MET = "goal_met"
    SETTLE_DRAIN_TIMEOUT = "settle_drain_timeout"
    KILLED_BY_PLANNER = "killed_by_planner"
    WORK_PAUSED_BY_USER = "work_paused_by_user"
    WORK_CANCELLED_BY_USER = "work_cancelled_by_user"
    WORK_FINISHED = "work_finished"
    PAUSED_RACE_GUARD = "paused_race_guard"
    CHAT_STOPPED_BY_USER = "chat_stopped_by_user"
    SHUTDOWN = "shutdown"
    RUN_HARD_TIMEOUT = "run_hard_timeout"


_BUDGET_REASONS = {TerminalReason.MAX_TURNS, TerminalReason.TIMEOUT}
_ABORT_REASONS = {TerminalReason.ABORTED_STREAMING, TerminalReason.ABORTED_TOOLS}
_NON_DONE_STATES = {
    TerminalReason.MAX_TURNS: "exhausted",
    TerminalReason.TIMEOUT: "exhausted",
    TerminalReason.MODEL_ERROR: "blocked",
    TerminalReason.BLOCKING_LIMIT: "blocked",
    TerminalReason.PROMPT_TOO_LONG: "blocked",
    TerminalReason.IMAGE_ERROR: "blocked",
    TerminalReason.STOP_HOOK_PREVENTED: "blocked",
    TerminalReason.HOOK_STOPPED: "stopped",
    TerminalReason.ABORTED_STREAMING: "stopped",
    TerminalReason.ABORTED_TOOLS: "stopped",
    TerminalReason.CONTEXT_CANCELED: "stopped",
}


def reason_to_intent_state(reason: TerminalReason | str | None) -> str:
    """Map a terminal reason to the intent state it implies.

    Args:
        reason: Terminal reason value or enum.

    Returns:
        One of ``done``, ``exhausted``, ``blocked`` or ``stopped``.
    """
    try:
        value = reason if isinstance(reason, TerminalReason) else TerminalReason(str(reason or ""))
    except ValueError:
        return "blocked"
    if value is TerminalReason.COMPLETED:
        return "done"
    return _NON_DONE_STATES.get(value, "blocked")


def is_budget_reason(reason: TerminalReason | str | None) -> bool:
    """Return whether a reason means the run used its budget without finishing."""
    try:
        value = reason if isinstance(reason, TerminalReason) else TerminalReason(str(reason or ""))
    except ValueError:
        return False
    return value in _BUDGET_REASONS


def is_abort_reason(reason: TerminalReason | str | None) -> bool:
    """Return whether a reason is a cancellation. Never raises."""
    try:
        value = reason if isinstance(reason, TerminalReason) else TerminalReason(str(reason or ""))
    except ValueError:
        return False
    return value in _ABORT_REASONS


def fallback_summary(reason: TerminalReason | str | None, intent_text: str = "") -> str:
    """Return a compact human summary for a run with no final text.

    Args:
        reason: Terminal reason value or enum.
        intent_text: Intent the run was executing.

    Returns:
        One short line that names the terminal reason and the intent.
    """
    try:
        value = reason if isinstance(reason, TerminalReason) else TerminalReason(str(reason or ""))
    except ValueError:
        value = TerminalReason.CONTEXT_CANCELED
    label = intent_text.strip()[:120] or "the assigned intent"
    if value is TerminalReason.MAX_TURNS:
        return f"exhausted the turn budget while working on {label}; partial results were written back"
    if value is TerminalReason.TIMEOUT:
        return f"hit the run timeout while working on {label}; partial results were written back"
    if value is TerminalReason.MODEL_ERROR:
        return f"the model failed before completing {label}; the intent did not really run"
    if value is TerminalReason.COMPLETED:
        return f"the run completed {label} without a text summary"
    if value in _ABORT_REASONS:
        return f"the run was cancelled while working on {label}"
    return f"the run ended with {value.value} while working on {label}"

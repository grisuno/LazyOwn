"""Settlement (wrap-up) policy for every loop lane.

Two families exist because they mean different things. ``per_run`` says the
current run is out of steps; the loop will continue later, so the agent should
persist what it has and keep planning. ``task_timeout`` says the whole task is
over, so the planner must stop generating work and judge goals one last time.

The prompt body is data (and can be overridden). Which tools are disabled, and
how many turns the settlement gets, are code-owned policy so no override can
silence the stop-probing guardrail.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from modules.loop.harness_prompts import effective_wrapup

PER_RUN = "per_run"
TASK_TIMEOUT = "task_timeout"

_SETTLEMENT_TURNS = 10

_EXECUTION_TOOLS = ("Bash", "bash", "run_command", "exec", "shell", "shell_open", "shell_send")
_PLANNING_TOOLS = ("add_intent", "steer_work", "kill_work")

_PER_RUN_DISABLED = {
    "worker": _EXECUTION_TOOLS,
    "planner": (),
    "mainagent": (),
}

_TASK_TIMEOUT_DISABLED = {
    "worker": _EXECUTION_TOOLS,
    "planner": _PLANNING_TOOLS,
}


@dataclass(frozen=True)
class Settlement:
    """Settlement instruction handed to a harness lane.

    Attributes:
        prompt: Settlement prompt body.
        disabled_tools: Tool names that must not be available in settlement.
        max_turns: Turn budget for the settlement phase.
    """

    prompt: str
    disabled_tools: tuple[str, ...] = field(default_factory=tuple)
    max_turns: int = _SETTLEMENT_TURNS


def normalize_family(family: str | None) -> str:
    """Return the canonical settlement family.

    Args:
        family: ``per_run``, ``task_timeout``, or an alias.

    Returns:
        ``task_timeout`` for timeout aliases, otherwise ``per_run``.
    """
    value = str(family or "").strip().lower().replace("-", "_")
    if value in ("task_timeout", "timeout", "task"):
        return TASK_TIMEOUT
    return PER_RUN


def settlement(agent: str, family: str = PER_RUN) -> Settlement:
    """Return the settlement policy for one lane and family.

    Args:
        agent: Lane key (``worker``, ``planner``, ``mainagent``, ...).
        family: ``per_run`` or ``task_timeout``.

    Returns:
        The settlement policy. Unknown lanes get the generic prompt and no
        disabled tools, but still a bounded turn budget.
    """
    key = str(agent or "").strip().lower()
    kind = normalize_family(family)
    if kind == TASK_TIMEOUT:
        prompt = effective_wrapup(key, TASK_TIMEOUT) or effective_wrapup(key, PER_RUN)
        disabled = _TASK_TIMEOUT_DISABLED.get(key, ())
    else:
        prompt = effective_wrapup(key, PER_RUN)
        disabled = _PER_RUN_DISABLED.get(key, ())
    return Settlement(prompt=prompt, disabled_tools=tuple(disabled), max_turns=_SETTLEMENT_TURNS)


def settlement_turns(agent: str) -> int:
    """Return the default settlement turn budget for a lane.

    Args:
        agent: Lane key.

    Returns:
        The fixed settlement turn budget.
    """
    return _SETTLEMENT_TURNS

"""Worker lane contract: what a worker may write, and what settlement may run.

The worker writes three kinds of node (asset, fact, finding) and never plans.
Narrowing is enforced here rather than trusted to the prompt: planning tools are
removed from a worker mapping, and settlement removes execution tools so a
budget-ended run cannot start a new probe.
"""

from __future__ import annotations

from dataclasses import dataclass

from modules.loop import terminal_reason, tool_registry, wrapup

PLANNING_TOOLS = frozenset(
    {
        "add_intent",
        "steer_work",
        "kill_work",
        "report_planning_wait",
        "todo_write",
        "prove_goal",
        "finish_plan",
        "set_goals",
        "set_constraints",
    }
)


@dataclass
class WriteCounts:
    """How much a worker intent persisted.

    Attributes:
        facts: Fact nodes written for the intent.
        assets: New assets registered.
        findings: Findings reported.
    """

    facts: int = 0
    assets: int = 0
    findings: int = 0

    @property
    def persisted(self) -> bool:
        """Return whether the intent left any durable evidence."""
        return bool(self.facts or self.assets or self.findings)

    def as_dict(self) -> dict:
        """Return the counts as a plain mapping."""
        return {"facts": self.facts, "assets": self.assets, "findings": self.findings}

    def add(self, kind: str, count: int = 1) -> None:
        """Increment one write count.

        Args:
            kind: ``facts``, ``assets`` or ``findings``.
            count: Amount to add.
        """
        if kind in ("facts", "assets", "findings"):
            setattr(self, kind, getattr(self, kind) + int(count))


def worker_lane_names() -> set[str]:
    """Return the default worker tool names.

    Returns:
        The tool registry's worker bindings.
    """
    return tool_registry.bindings_for("worker")


def narrow(tools: dict) -> dict:
    """Remove planning tools from a worker tool mapping.

    Args:
        tools: ``{name: handler}`` assembled for a worker.

    Returns:
        A new mapping without planning tools.
    """
    return {name: tool for name, tool in tools.items() if name not in PLANNING_TOOLS}


def narrow_specs(specs: list[dict]) -> list[dict]:
    """Remove planning tools from tool specs before an agent session.

    Args:
        specs: Tool specifications with a ``name`` field.

    Returns:
        Specs without planning-only tools.
    """
    return [spec for spec in (specs or []) if str(spec.get("name", "")) not in PLANNING_TOOLS]


def settlement_specs(
    specs: list[dict], agent: str = "worker", family: str = wrapup.PER_RUN
) -> list[dict]:
    """Remove settlement-disabled tools from tool specs.

    Args:
        specs: Tool specifications with a ``name`` field.
        agent: Lane key.
        family: ``per_run`` or ``task_timeout``.

    Returns:
        Specs allowed by the settlement policy.
    """
    disabled = set(wrapup.settlement(agent, family).disabled_tools)
    return [spec for spec in (specs or []) if str(spec.get("name", "")) not in disabled]


def settlement_toolset(tools: dict, agent: str = "worker", family: str = wrapup.PER_RUN) -> dict:
    """Remove tools disabled by the settlement policy.

    Args:
        tools: ``{name: handler}`` available to the agent.
        agent: Lane key.
        family: ``per_run`` or ``task_timeout``.

    Returns:
        A new mapping without the policy's disabled tools.
    """
    disabled = set(wrapup.settlement(agent, family).disabled_tools)
    return {name: tool for name, tool in tools.items() if name not in disabled}


def terminal_state(reason: str) -> str:
    """Map a terminal reason to the intent state a worker records.

    Args:
        reason: Terminal reason value.

    Returns:
        ``done``, ``exhausted``, ``blocked`` or ``stopped``.
    """
    return terminal_reason.reason_to_intent_state(reason)

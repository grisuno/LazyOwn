"""Compact coordination snapshot for planner and worker prompts.

The brief answers the questions a worker would otherwise spend turns reading
peer traces for: which goals are active, which intents are in flight and who
holds them, which hosts are leased, which hypotheses and capabilities are
live, and what the latest facts and findings are. Goals and lease status stay
plain; agent- and target-derived summaries are fenced as untrusted data.
"""

from __future__ import annotations

import json

RECENT_CAP = 5
INTENT_CAP = 20
GOAL_CAP = 20
DEFAULT_MAX_CHARS = 2200


def _trunc(value: object, limit: int = 160) -> str:
    """Collapse whitespace and truncate one text field."""
    text = " ".join(str(value or "").split())
    return text[:limit]


def _lease_rows(task_id: str) -> list[dict]:
    """Return live mutation/claim leases for one task."""
    try:
        from modules.loop.leases import LeaseStore

        return LeaseStore().list_active(task_id)
    except Exception:
        return []


def build(task_id: str, graph, assets=None, store=None, recent: int = RECENT_CAP) -> dict:
    """Assemble the task brief from live loop stores.

    Args:
        task_id: Task identifier.
        graph: Exploration graph.
        assets: Optional asset graph (reserved for scope annotations).
        store: Optional task store.
        recent: Number of latest facts and findings to include.

    Returns:
        Mapping with active goals, in-flight intents, leases, open
        hypotheses, capabilities and the latest facts/findings.
    """
    del assets, store
    brief: dict = {
        "active_goals": [],
        "open_and_running_intents": [],
        "lease_status": [],
        "open_hypotheses": [],
        "closed_hypotheses": [],
        "capabilities_held": [],
        "capabilities_required": [],
        "last_facts": [],
        "last_findings": [],
        "apt_experience": "",
        "observation_blindspots": "",
        "planning_progress": "",
        "sensor_priors": "",
    }
    try:
        for goal in graph.list("goal"):
            if goal.state == "done":
                continue
            brief["active_goals"].append({"id": goal.node_id, "state": goal.state, "summary": _trunc(goal.text)})
            if len(brief["active_goals"]) >= GOAL_CAP:
                break
    except Exception:
        pass
    leases = _lease_rows(task_id)
    brief["lease_status"] = leases
    holders = {int(row["node_id"]): str(row.get("worker", "")) for row in leases}
    try:
        for intent in graph.list("intent"):
            if intent.state not in ("pending", "open", "running", "paused"):
                continue
            row = {"id": intent.node_id, "state": intent.state, "summary": _trunc(intent.text)}
            holder = holders.get(int(intent.node_id))
            if holder:
                row["holder"] = holder
            brief["open_and_running_intents"].append(row)
            if len(brief["open_and_running_intents"]) >= INTENT_CAP:
                break
    except Exception:
        pass
    try:
        from modules.loop import hypotheses

        open_rows, closed_rows = hypotheses.overview(graph)
        brief["open_hypotheses"] = open_rows[:8]
        brief["closed_hypotheses"] = closed_rows[-5:]
    except Exception:
        pass
    try:
        from modules.loop import capabilities

        rows = capabilities.overview(graph)
        brief["capabilities_held"] = rows["held"][:8]
        brief["capabilities_required"] = rows["required"][:8]
    except Exception:
        pass
    try:
        facts = [
            node
            for node in graph.list("fact")
            if (node.meta or {}).get("subtype") not in ("capability", "hypothesis")
            and not (node.meta or {}).get("cold_digest")
        ]
        brief["last_facts"] = [{"id": node.node_id, "summary": _trunc(node.text)} for node in facts[-max(1, recent) :]]
    except Exception:
        pass
    try:
        findings = graph.list("finding")
        brief["last_findings"] = [
            {
                "id": node.node_id,
                "summary": _trunc(node.text),
                "severity": _trunc((node.meta or {}).get("severity", ""), 40),
                "poe_level": int((node.meta or {}).get("poe_level", 0) or 0),
                "verification": _trunc((node.meta or {}).get("verification", ""), 40),
            }
            for node in findings[-max(1, recent) :]
        ]
    except Exception:
        pass
    try:
        from modules.apt_distil import worker_block

        brief["apt_experience"] = worker_block(task_id, limit=5)
    except Exception:
        pass
    try:
        from modules.loop import observation_blindspots

        brief["observation_blindspots"] = observation_blindspots.planner_block(task_id, graph=graph)
    except Exception:
        pass
    try:
        from modules.loop import planner_progress

        brief["planning_progress"] = planner_progress.render(task_id)
    except Exception:
        pass
    try:
        from modules import sensor_priors

        brief["sensor_priors"] = sensor_priors.prompt_block(task_id, graph)
    except Exception:
        pass
    return brief


def render(brief: dict, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Render a brief as a bounded prompt block.

    Args:
        brief: Mapping produced by :func:`build`.
        max_chars: Hard character cap for the rendered block.

    Returns:
        Prompt text, or an empty string when the brief carries nothing.
    """
    if not isinstance(brief, dict):
        return ""
    header = {
        "active_goals": brief.get("active_goals", []),
        "lease_status": brief.get("lease_status", []),
    }
    derived = {
        "open_and_running_intents": brief.get("open_and_running_intents", []),
        "open_hypotheses": brief.get("open_hypotheses", []),
        "closed_hypotheses": brief.get("closed_hypotheses", []),
        "capabilities_held": brief.get("capabilities_held", []),
        "capabilities_required": brief.get("capabilities_required", []),
        "last_facts": brief.get("last_facts", []),
        "last_findings": brief.get("last_findings", []),
        "apt_experience": brief.get("apt_experience", ""),
        "observation_blindspots": brief.get("observation_blindspots", ""),
        "planning_progress": brief.get("planning_progress", ""),
        "sensor_priors": brief.get("sensor_priors", ""),
    }
    if not any(header.values()) and not any(derived.values()):
        return ""
    try:
        header_text = json.dumps(header, default=str)
        derived_text = json.dumps(derived, default=str)
        try:
            from modules.loop import content_policy

            if content_policy.enabled():
                derived_text = content_policy.sanitize(derived_text, "task_brief")
            else:
                from modules.loop.boundary import fence

                derived_text = fence("task_brief", derived_text)
        except Exception:
            from modules.loop.boundary import fence

            derived_text = fence("task_brief", derived_text)
    except Exception:
        return ""
    block = (
        "\n\n[task_brief (live coordination summary; prefer it over reading peer traces)]:\n"
        f"{header_text}\n{derived_text}"
    )
    return block[:max_chars]


def as_json(brief: dict) -> str:
    """Serialise a brief for a model-facing tool result."""
    return json.dumps(brief, default=str)[:4000]

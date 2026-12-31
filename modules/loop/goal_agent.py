"""Goals agent: constraint extraction, scope registration, and goal decomposition.

The goals lane runs before the task exists as a graph owner. It uses a bounded
tool loop so the model must externalise constraints, scope, and goals through
code-owned setters. The collected values are the only source of truth; when the
model is unavailable, empty, or malformed, the deterministic extractors remain
the fallback.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from modules.loop import harness_prompts

MAX_GOALS = 6
MAX_TURNS = 8
_SCOPE_KINDS = {"subdomain", "root_domain", "ip", "cidr", "service"}
_CONSTRAINT_TYPES = {"allow", "deny"}


@dataclass
class GoalAgentResult:
    """Values produced by the goals lane.

    Attributes:
        goals: Verifiable goal specs with ``text`` and ``vulnclass``.
        scope: Scope items with ``kind``, ``value`` and ``reason``.
        constraints: Constraint items with ``type`` and ``text``.
        source: ``llm`` when the tool loop produced goals, else ``heuristic``.
        turns: Number of tool calls the model made.
    """

    goals: list[dict] = field(default_factory=list)
    scope: list[dict] = field(default_factory=list)
    constraints: list[dict] = field(default_factory=list)
    source: str = "heuristic"
    turns: int = 0


def _norm_text(value: object, limit: int = 300) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def normalize_scope(kind: str, value: str) -> tuple[str, str]:
    """Normalise one scope item without widening it.

    Args:
        kind: Requested scope kind.
        value: Raw value from the model.

    Returns:
        ``(kind, value)`` with scheme, path and port removed, a root domain
        downgraded to a subdomain when it carries a subdomain, and an empty
        value when the input cannot be a scope item.
    """
    key = str(kind or "").strip().lower()
    raw = str(value or "").strip().lower()
    if not raw:
        return "", ""
    if key in ("ip", "cidr"):
        return key, raw.split()[0][:120]
    host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", raw)
    host = host.split("/")[0].split(":")[0].strip(" .")
    if not host or " " in host:
        return "", ""
    if key not in _SCOPE_KINDS:
        key = "subdomain"
    if key == "root_domain" and host.count(".") > 1:
        key = "subdomain"
    return key, host[:200]


def normalize_constraint(kind: str, text: str) -> dict | None:
    """Normalise one operating constraint.

    Args:
        kind: ``allow`` or ``deny``; an unknown value becomes ``deny``.
        text: Constraint sentence.

    Returns:
        ``{"type", "text"}``, or ``None`` when the text is empty.
    """
    body = _norm_text(text, 300)
    if not body:
        return None
    key = str(kind or "").strip().lower()
    return {"type": key if key in _CONSTRAINT_TYPES else "deny", "text": body}


def normalize_goal(spec: object) -> dict | None:
    """Normalise one goal spec.

    Args:
        spec: A string or a mapping with ``text`` and optional ``vulnclass``.

    Returns:
        ``{"text", "vulnclass"}`` or ``None`` when the text is empty.
    """
    if isinstance(spec, dict):
        text = _norm_text(spec.get("text") or spec.get("goal") or spec.get("summary"))
        vuln = _norm_text(spec.get("vulnclass") or spec.get("vuln_class"), 80).lower()
    else:
        text = _norm_text(spec)
        vuln = ""
    if not text:
        return None
    return {"text": text, "vulnclass": vuln}


def _collect_constraints(items: object) -> list[dict]:
    rows = items if isinstance(items, list) else [items]
    out: list[dict] = []
    for row in rows:
        if isinstance(row, dict):
            normalized = normalize_constraint(str(row.get("type", "")), str(row.get("text", "")))
        else:
            normalized = normalize_constraint("deny", str(row))
        if normalized and normalized not in out:
            out.append(normalized)
    return out


def _collect_scope(items: object) -> list[dict]:
    rows = items if isinstance(items, list) else [items]
    out: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind, value = normalize_scope(str(row.get("kind", "")), str(row.get("value", "")))
        if not kind or not value:
            continue
        reason = _norm_text(row.get("reason"), 200) or "declared by the goals agent"
        item = {"kind": kind, "value": value, "reason": reason}
        if item not in out:
            out.append(item)
    return out


def _collect_goals(items: object) -> list[dict]:
    rows = items if isinstance(items, list) else [items]
    out: list[dict] = []
    for row in rows:
        normalized = normalize_goal(row)
        if normalized and normalized not in out:
            out.append(normalized)
        if len(out) >= MAX_GOALS:
            break
    return out


def _heuristic(goal: str, description: str, store=None, task_id: str = "") -> GoalAgentResult:
    result = GoalAgentResult(source="heuristic")
    try:
        from modules.lazy_loop import decompose_goals, extract_constraint_items, extract_scope_items

        result.goals = _collect_goals(decompose_goals(goal, description))
        result.scope = _collect_scope(extract_scope_items(goal, description))
        result.constraints = _collect_constraints(
            [
                {"type": item.get("type", ""), "text": item.get("text", "")}
                for item in extract_constraint_items(goal, description)
            ]
        )
    except Exception:
        result.goals = _collect_goals(goal)
    return result


def decompose_with_agent(
    goal: str,
    description: str = "",
    *,
    store=None,
    task_id: str = "",
    pool=None,
    max_turns: int = MAX_TURNS,
) -> GoalAgentResult:
    """Run the goals lane and return its collected values.

    Args:
        goal: Task goal text.
        description: Operator notes.
        store: Optional task store used to resolve a per-task model chain.
        task_id: Task id for model-chain lookup and usage accounting.
        pool: Optional ``LlmPool``-compatible object; a fresh pool is built
            when omitted.
        max_turns: Hard bound on goals-lane tool turns.

    Returns:
        The goals, scope, and constraints the lane registered. The heuristic
        extractor supplies the result whenever the model is unavailable or
        produces no goal.
    """
    result = GoalAgentResult()
    members: list[dict] = []
    try:
        if pool is None:
            from modules.lazy_loop import LlmPool

            pool = LlmPool()
        if store is not None and task_id:
            from modules.lazy_loop import task_llm_chain

            members = task_llm_chain(store, task_id, role="planner") or []
        members = members or pool.members()
    except Exception:
        members = []
    if pool is None or not members:
        fallback = _heuristic(goal, description, store, task_id)
        fallback.turns = 0
        return fallback

    def set_constraints(constraints=None, **_kwargs: object) -> str:
        result.constraints.extend(item for item in _collect_constraints(constraints) if item not in result.constraints)
        return f"constraints registered: {len(result.constraints)}"

    def add_task_scope(kind: str = "", value: str = "", reason: str = "", **_kwargs: object) -> str:
        items = _collect_scope({"kind": kind, "value": value, "reason": reason})
        if not items:
            return "rejected: invalid scope"
        result.scope.extend(item for item in items if item not in result.scope)
        return f"scope registered: {items[0]['kind']}:{items[0]['value']}"

    def set_goals(goals=None, **_kwargs: object) -> str:
        result.goals = _collect_goals(goals)
        return f"goals registered: {len(result.goals)}"

    tools = {
        "set_constraints": set_constraints,
        "add_task_scope": add_task_scope,
        "set_goals": set_goals,
        "finish": lambda **_kwargs: "done",
        "finish_plan": lambda **_kwargs: "done",
    }
    system = harness_prompts.effective("goals") + harness_prompts.goals_scope_tail()
    user = f"Task goal: {str(goal or '')[:1000]}\nOperator notes: {str(description or '')[:700]}"
    try:
        from modules.loop.tool_protocol import run_tool_loop

        loop = run_tool_loop(
            pool=pool,
            members=members,
            system_prompt=system,
            user_prompt=user,
            tools=tools,
            max_turns=max(1, min(MAX_TURNS, int(max_turns or MAX_TURNS))),
            max_tokens=900,
            task_id=task_id,
            finish_tools=("finish", "finish_plan"),
        )
        result.turns = int(loop.get("turns", 0) or 0)
    except Exception:
        result.turns = 0
    if result.goals:
        result.source = "llm"
        return result
    fallback = _heuristic(goal, description, store, task_id)
    fallback.scope = result.scope or fallback.scope
    fallback.constraints = result.constraints or fallback.constraints
    fallback.turns = result.turns
    return fallback

"""Tests for the goals lane."""

from __future__ import annotations

import json

from modules.loop import goal_agent


class _Pool:
    def __init__(self, replies: list[str]):
        self.replies = list(replies)
        self.prompts: list[str] = []

    def members(self) -> list[dict]:
        return [{"model": "fake"}]

    def complete(self, prompt: str, **_kwargs: object) -> str:
        self.prompts.append(prompt)
        if not self.replies:
            return "{}"
        return self.replies.pop(0)


def test_no_model_uses_heuristic():
    class _Empty:
        def members(self) -> list[dict]:
            return []

    result = goal_agent.decompose_with_agent("assess 10.0.0.5 and gain a shell", pool=_Empty())
    assert result.source == "heuristic"
    assert result.goals


def test_tool_loop_registers_constraints_scope_and_goals():
    pool = _Pool(
        [
            json.dumps(
                {
                    "tool": "set_constraints",
                    "args": {"constraints": [{"type": "deny", "text": "do not scan ports 1-1000 on 10.0.0.5"}]},
                }
            ),
            json.dumps(
                {
                    "tool": "add_task_scope",
                    "args": {"kind": "subdomain", "value": "a.example.com", "reason": "goal names it"},
                }
            ),
            json.dumps(
                {
                    "tool": "set_goals",
                    "args": {"goals": [{"text": "Obtain a shell on a.example.com", "vulnclass": "rce"}]},
                }
            ),
            json.dumps({"tool": "finish", "args": {}}),
        ]
    )
    result = goal_agent.decompose_with_agent("own https://a.example.com", "no brute force", pool=pool, task_id="t0001")
    assert result.source == "llm"
    assert result.constraints == [{"type": "deny", "text": "do not scan ports 1-1000 on 10.0.0.5"}]
    assert result.scope == [{"kind": "subdomain", "value": "a.example.com", "reason": "goal names it"}]
    assert result.goals == [{"text": "Obtain a shell on a.example.com", "vulnclass": "rce"}]


def test_scope_never_widens_to_root():
    assert goal_agent.normalize_scope("root_domain", "a.example.com") == ("subdomain", "a.example.com")
    assert goal_agent.normalize_scope("subdomain", "https://a.example.com/path?x=1") == ("subdomain", "a.example.com")
    assert goal_agent.normalize_scope("ip", "10.0.0.5") == ("ip", "10.0.0.5")


def test_unknown_constraint_type_is_deny():
    assert goal_agent.normalize_constraint("maybe", "do not touch prod")["type"] == "deny"


def test_empty_goals_fall_back_to_heuristic():
    pool = _Pool([json.dumps({"tool": "finish", "args": {}})])
    result = goal_agent.decompose_with_agent("assess 10.0.0.5", pool=pool)
    assert result.source == "heuristic"
    assert result.goals


def test_goals_cap():
    pool = _Pool(
        [
            json.dumps({"tool": "set_goals", "args": {"goals": [{"text": f"goal {i}"} for i in range(10)]}}),
            json.dumps({"tool": "finish", "args": {}}),
        ]
    )
    result = goal_agent.decompose_with_agent("assess 10.0.0.5", pool=pool)
    assert len(result.goals) == goal_agent.MAX_GOALS

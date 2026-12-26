"""Challenger review must use a member distinct from the planner model."""

from __future__ import annotations

from modules.loop import falsifier, swarm_roles


class _Pool:
    def __init__(self, members):
        self._members = list(members)
        self.calls: list[dict] = []

    def members(self):
        return list(self._members)

    def complete(self, prompt, max_tokens=256, members=None, role="", **_kwargs):
        self.calls.append({"prompt": prompt, "members": members, "role": role, "max_tokens": max_tokens})
        return "REJECT: looks like a decoy"


def test_challenger_excludes_planner_model_and_uses_verifier_role(monkeypatch):
    monkeypatch.setattr(falsifier, "_config", lambda: {"challenger": True})
    monkeypatch.setattr("modules.lazy_loop.LlmPool", lambda: pool)
    monkeypatch.setattr(swarm_roles, "CONFORMANCE_PATH", "/nonexistent.json")
    monkeypatch.setattr(swarm_roles, "_verb_matches", lambda intent, role: ())
    pool = _Pool(
        [
            {"name": "main", "model": "llamacpp:qwen-14b", "priority": 9},
            {"name": "small", "model": "llamacpp:qwen-4b", "priority": 1},
        ]
    )
    result = falsifier.challenger_review("finding x", "evidence y", planner_model="llamacpp:qwen-14b")
    assert result["available"] is True
    assert result["verdict"] == "reject"
    assert result["model"] == "llamacpp:qwen-4b"
    assert len(pool.calls) == 1
    members = pool.calls[0]["members"]
    assert len(members) == 1 and members[0]["name"] == "small"
    assert pool.calls[0]["role"] == "verifier"


def test_challenger_unavailable_when_only_planner_model_exists(monkeypatch):
    monkeypatch.setattr(falsifier, "_config", lambda: {"challenger": True})
    pool = _Pool([{"name": "main", "model": "llamacpp:qwen-14b", "priority": 9}])
    monkeypatch.setattr("modules.lazy_loop.LlmPool", lambda: pool)
    result = falsifier.challenger_review("finding x", "evidence y", planner_model="llamacpp:qwen-14b")
    assert result["available"] is False
    assert result["verdict"] == "unavailable"
    assert "distinct" in result["note"]
    assert pool.calls == []


def test_validator_order_prefers_smaller_distinct_member_by_default(monkeypatch):
    monkeypatch.setattr(falsifier, "_config", lambda: {"challenger": True})
    pool = _Pool(
        [
            {"name": "planner", "model": "llamacpp:qwen-14b", "priority": 9},
            {"name": "verifier", "model": "llamacpp:qwen-4b", "priority": 1},
        ]
    )
    monkeypatch.setattr("modules.lazy_loop.LlmPool", lambda: pool)
    monkeypatch.setattr(swarm_roles, "CONFORMANCE_PATH", "/nonexistent.json")
    monkeypatch.setattr(swarm_roles, "_verb_matches", lambda intent, role: ())
    result = falsifier.challenger_review("finding", "evidence")
    assert result["available"] is True
    assert result["model"] == "llamacpp:qwen-4b"

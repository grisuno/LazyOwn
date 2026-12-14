"""BDD for the shared JSON tool protocol and the agentic planner."""

from __future__ import annotations

import json

from modules.loop import paths as loop_paths


def test_parse_tool_call_shapes():
    from modules.loop.tool_protocol import parse_tool_call

    assert parse_tool_call('{"tool": "add_intent", "args": {"summary": "x"}}')["args"]["summary"] == "x"
    assert parse_tool_call('{"tool": "add_intent", "summary": "x"}')["args"]["summary"] == "x"
    assert parse_tool_call('{"name": "add_hint", "text": "lead"}')["tool"] == "add_hint"
    assert parse_tool_call('{"reason": "', allowed={"add_intent"}) is None
    assert parse_tool_call('{"tool": "nope"}', allowed={"add_intent"}) is None


class _FakePool:
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def members(self):
        return [{"name": "fake", "model": "llamacpp:local-model", "priority": 10}]

    def context_budget(self):
        return 2000

    def complete(self, prompt, **kwargs):
        self.prompts.append(prompt)
        return self.replies.pop(0) if self.replies else ""


def _engine(tmp_path, monkeypatch):
    import modules.lazy_loop as loop
    from modules.loop import state_db

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    monkeypatch.setattr(loop, "live_llm_allowed", lambda: True)
    from modules.lazy_engine import LazyEngine

    return loop, LazyEngine()


def test_agentic_planner_queues_intent_from_tool_call(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("collect bloodhound and move laterally")["task_id"]
    pool = _FakePool(
        [
            json.dumps({"tool": "add_intent", "args": {"summary": "Test SMB signing on 10.0.0.5", "priority": 7}}),
            json.dumps({"tool": "finish_plan", "args": {"summary": "queued"}}),
        ]
    )
    monkeypatch.setattr(loop, "LlmPool", lambda *a, **k: pool)
    planner = loop.Planner(
        task_id, engine.assets, loop.ExplorationGraph(task_id), loop.ActivityLog(task_id), engine.store
    )
    created = planner.plan(triggers=[{"kind": "enriched"}])
    assert [node.text for node in created] == ["Test SMB signing on 10.0.0.5"]
    assert any(node.text.startswith("Test SMB signing") for node in planner.graph.list("intent"))


def test_run_tool_loop_executes_and_stops():
    from modules.loop.tool_protocol import run_tool_loop

    pool = _FakePool(
        [
            json.dumps({"tool": "add_hint", "args": {"text": "one"}}),
            json.dumps({"tool": "add_hint", "args": {"text": "two"}}),
            json.dumps({"tool": "finish_plan", "args": {}}),
        ]
    )
    seen = []

    def add_hint(text=""):
        seen.append(text)
        return f"hint {text}"

    result = run_tool_loop(
        pool=pool,
        members=pool.members(),
        system_prompt="sys",
        user_prompt="go",
        tools={"add_hint": add_hint},
        max_turns=4,
        finish_tools=("finish_plan",),
    )
    assert result["finished"] is True
    assert seen == ["one", "two"]
    assert result["tool_calls"] == ["add_hint", "add_hint", "finish_plan"]


def test_explicit_action_intent_and_framework_prefix():
    from modules.lazy_loop import _explicit_action_intent
    from modules.loop.command_sanitize import strip_framework_prefix

    assert _explicit_action_intent("run action: bloodhound 192.168.56.10")
    assert _explicit_action_intent("auto autopivot 192.168.56.10")
    assert not _explicit_action_intent("gain initial access on 192.168.56.10")
    assert strip_framework_prefix("lazyown bloodhound 192.168.56.10") == "bloodhound 192.168.56.10"
    assert (
        strip_framework_prefix("cd /home/grisun0/LazyOwn && python3 -m lazyown bloodhound 192.168.56.10")
        == "bloodhound 192.168.56.10"
    )


def test_environment_probe_is_rejected_for_campaign_intent():
    from modules.loop.worker_agentic import _is_environment_probe

    assert _is_environment_probe("cd /home/grisun0/LazyOwn && ls", "gain initial access")
    assert _is_environment_probe("python -c 'import sys'", "gain initial access")
    assert not _is_environment_probe("smbclient -L //192.168.56.10", "gain initial access")
    assert not _is_environment_probe("ls sessions/*.zip", "collect bloodhound zip")


def test_agentic_planner_tolerates_prose_and_markdown_json(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("test SMB on 10.0.0.5")["task_id"]
    pool = _FakePool(
        [
            'I will inspect the situation first.\n```json\n{"tool": "add_intent", "args": {"summary": "Test SMB signing on 10.0.0.5", "priority": 7}}\n```',
            "**Tool Call: `finish_plan`**\n```json\n{}\n```",
        ]
    )
    monkeypatch.setattr(loop, "LlmPool", lambda *a, **k: pool)
    planner = loop.Planner(
        task_id, engine.assets, loop.ExplorationGraph(task_id), loop.ActivityLog(task_id), engine.store
    )
    created = planner.plan(triggers=[{"kind": "heartbeat"}])
    assert [node.text for node in created] == ["Test SMB signing on 10.0.0.5"]

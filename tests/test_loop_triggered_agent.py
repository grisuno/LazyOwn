"""BDD for event-driven specialist agents (triggered runs).

Given a persistent trigger that declares an agent role and message,
When the loop fires the trigger,
Then a bounded specialist turn runs and its reply lands in the graph as
the configured node kind (fact, hint or intent), never as a silent drop.
Failures stay soft and never raise into the orchestration round.
"""

from __future__ import annotations

import pytest

from modules.loop import paths as loop_paths


def _isolated(tmp_path, monkeypatch):
    """Point every loop store at tmp_path and return the lazy_loop module."""
    import modules.lazy_loop as loop
    from modules.loop import state_db

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    return loop


class _Pool:
    """Minimal LlmPool double returning a canned reply."""

    def __init__(self, reply: str = "found a promising pivot via SMB signing") -> None:
        self.reply = reply
        self.prompts: list[str] = []

    def complete(self, prompt: str, max_tokens: int = 0, task_id: str = "", **kwargs):
        self.prompts.append(prompt)
        return self.reply


@pytest.fixture()
def agent_env(tmp_path, monkeypatch):
    loop = _isolated(tmp_path, monkeypatch)
    task = loop.TaskStore().create("specialist trigger test")
    graph = loop.ExplorationGraph(task.task_id)
    activity = loop.ActivityLog(task.task_id)
    return loop, task.task_id, graph, activity


def test_spec_for_requires_agent_and_defaults_action():
    from modules.loop.triggered_agent import spec_for

    assert spec_for({"kind": "finding", "id": 1, "message": "x"}) is None
    spec = spec_for({"kind": "finding", "id": 1, "agent": "reporter", "message": "write it"})
    assert spec is not None
    assert spec["agent"] == "reporter"
    assert spec["action"] == "fact"
    assert spec["message"] == "write it"


def test_trigger_store_persists_agent_fields_and_due_carries_them(tmp_path, monkeypatch):
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    from modules.loop_triggers import TriggerStore

    store = TriggerStore("")
    item = store.add(
        "interval",
        every_sec=0.0,
        agent="intel",
        message="review new services",
        tools="graph_overview,list_findings",
        action="hint",
    )
    assert item["agent"] == "intel"
    assert item["action"] == "hint"
    assert item["tools"] == ["graph_overview", "list_findings"]
    fired = store.due("", None, None)
    assert fired
    assert fired[0]["agent"] == "intel"
    assert fired[0]["message"] == "review new services"
    assert fired[0]["action"] == "hint"


def test_run_one_writes_fact_through_pool_fallback(agent_env):
    from modules.loop.triggered_agent import run_one, spec_for

    loop, task_id, graph, activity = agent_env
    spec = spec_for({"kind": "finding", "id": 3, "agent": "planner", "message": "what next?"})
    pool = _Pool("focus the web tier next")
    # A session runner that yields nothing forces the one-shot pool path,
    # so the test never touches a real backend.
    outcome = run_one(
        spec,
        task_id=task_id,
        graph=graph,
        activity=activity,
        store=loop.TaskStore(),
        pool=pool,
        session_runner=lambda **kwargs: {"reply": ""},
    )
    assert outcome["ok"] is True
    assert outcome["kind"] == "fact"
    facts = graph.list("fact")
    assert any("focus the web tier next" in node.text for node in facts)
    assert pool.prompts and "what next?" in pool.prompts[0]


def test_run_one_hint_action_creates_pending_hint(agent_env):
    from modules.loop.triggered_agent import run_one, spec_for

    loop, task_id, graph, activity = agent_env
    spec = spec_for({"kind": "goal", "id": 4, "agent": "intel", "message": "review", "action": "hint"})
    outcome = run_one(
        spec,
        task_id=task_id,
        graph=graph,
        activity=activity,
        store=loop.TaskStore(),
        pool=_Pool(),
        session_runner=lambda **kwargs: {"reply": "verify the exposed admin panel"},
    )
    assert outcome["ok"] is True
    assert outcome["kind"] == "hint"
    hints = graph.list("hint")
    assert any(node.state == "pending" and "admin panel" in node.text for node in hints)


def test_run_hits_skips_triggers_without_agent(agent_env):
    from modules.loop.triggered_agent import run_hits

    loop, task_id, graph, activity = agent_env
    assert (
        run_hits(
            [{"kind": "interval", "id": 1}], task_id=task_id, graph=graph, activity=activity, store=loop.TaskStore()
        )
        == []
    )


def test_dispatch_hits_runs_inline_under_fake_thread(agent_env, monkeypatch):
    from modules.loop import triggered_agent

    loop, task_id, graph, activity = agent_env

    class _InlineThread:
        def __init__(self, target=None, daemon=None, name=None):
            self._target = target

        def start(self):
            self._target()

    monkeypatch.setattr(triggered_agent.threading, "Thread", _InlineThread)
    monkeypatch.setattr(
        triggered_agent,
        "run_one",
        lambda spec, **kwargs: {"ok": True, "agent": spec["agent"], "kind": "fact"},
    )
    started = triggered_agent.dispatch_hits(
        [{"kind": "finding", "id": 9, "agent": "reporter", "message": "write report"}],
        task_id=task_id,
        graph=graph,
        activity=activity,
        store=loop.TaskStore(),
    )
    assert started == [f"{task_id}:reporter:9"]
    # The in-flight key is released after the run.
    assert not triggered_agent._INFLIGHT

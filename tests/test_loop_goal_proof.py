"""Proof gate: a goal closes only with observed evidence and a met quantity."""

from __future__ import annotations

from modules.loop import paths as loop_paths


def _planner(tmp_path, monkeypatch):
    import core.config as config
    import modules.lazy_loop as loop
    from modules.lazy_engine import LazyEngine
    from modules.loop import state_db

    monkeypatch.setattr(config, "load_payload", lambda: {"loop_fact_gate": False})
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    engine = LazyEngine()
    task_id = engine.create_task("assess 10.0.0.5")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    planner = loop.Planner(task_id, engine.assets, graph, loop.ActivityLog(task_id), engine.store)
    return loop, engine, task_id, graph, planner


def _finding(graph, text):
    return graph.add_node(
        "finding",
        text,
        state="done",
        meta={"status": "verified", "evidence": "request/response captured", "severity": "high"},
    )


def test_quantitative_goal_needs_enough_findings(tmp_path, monkeypatch):
    loop, engine, task_id, graph, planner = _planner(tmp_path, monkeypatch)
    goal = graph.add_node("goal", "collect 2 flags", state="pending")
    first = _finding(graph, "flag one")
    tools = planner._planner_toolset([], set())

    assert "requires 2 findings" in tools["prove_goal"](goal.node_id, evidence_id=first.node_id)
    assert graph.get(goal.node_id).state == "pending"

    second = _finding(graph, "flag two")
    assert tools["prove_goal"](goal.node_id, evidence_id=second.node_id) == "goal met"
    assert graph.get(goal.node_id).state == "done"


def test_text_claim_cannot_close_goal(tmp_path, monkeypatch):
    loop, engine, task_id, graph, planner = _planner(tmp_path, monkeypatch)
    goal = graph.add_node("goal", "own the host", state="pending")
    tools = planner._planner_toolset([], set())
    assert "needs evidence_id" in tools["prove_goal"](goal.node_id, evidence="I think it worked")


def test_inferred_fact_cannot_close_goal(tmp_path, monkeypatch):
    loop, engine, task_id, graph, planner = _planner(tmp_path, monkeypatch)
    goal = graph.add_node("goal", "own the host", state="pending")
    fact = graph.add_node(
        "fact",
        "looks exploitable",
        state="done",
        meta={"confidence": "inferred", "evidence": "version match"},
    )
    tools = planner._planner_toolset([], set())
    assert "not 'observed'" in tools["prove_goal"](goal.node_id, evidence_id=fact.node_id)

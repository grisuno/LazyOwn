"""Dedupe contract for planner intents."""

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


def test_same_summary_assets_and_lineage_is_duplicate(tmp_path, monkeypatch):
    loop, engine, task_id, graph, planner = _planner(tmp_path, monkeypatch)
    asset = engine.assets.insert("ip", "10.0.0.5", task_id=task_id)
    fact = graph.add_node("fact", "port 445 open", state="done")
    tools = planner._planner_toolset([], set())
    first = tools["add_intent"]("Test SMB signing on the host", asset_ids=[asset.asset_id], parent_ids=[fact.node_id])
    second = tools["add_intent"]("test  smb signing on the HOST", asset_ids=[asset.asset_id], parent_ids=[fact.node_id])
    assert "queued" in first
    assert "duplicate intent" in second
    assert len(graph.list("intent")) == 1


def test_different_assets_are_not_duplicate(tmp_path, monkeypatch):
    loop, engine, task_id, graph, planner = _planner(tmp_path, monkeypatch)
    one = engine.assets.insert("ip", "10.0.0.5", task_id=task_id)
    two = engine.assets.insert("ip", "10.0.0.6", task_id=task_id)
    tools = planner._planner_toolset([], set())
    assert "queued" in tools["add_intent"]("Test SMB signing", asset_ids=[one.asset_id])
    assert "queued" in tools["add_intent"]("Test SMB signing", asset_ids=[two.asset_id])
    assert len(graph.list("intent")) == 2


def test_different_lineage_is_not_duplicate(tmp_path, monkeypatch):
    loop, engine, task_id, graph, planner = _planner(tmp_path, monkeypatch)
    one = graph.add_node("fact", "port 445 open", state="done")
    two = graph.add_node("fact", "smb signing disabled", state="done")
    tools = planner._planner_toolset([], set())
    assert "queued" in tools["add_intent"]("Test SMB signing", parent_ids=[one.node_id])
    assert "queued" in tools["add_intent"]("Test SMB signing", parent_ids=[two.node_id])
    assert len(graph.list("intent")) == 2

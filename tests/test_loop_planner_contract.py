"""Server-side contract for the planner's add_intent tool."""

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


def test_batch_limit_is_four(tmp_path, monkeypatch):
    loop, engine, task_id, graph, planner = _planner(tmp_path, monkeypatch)
    tools = planner._planner_toolset([], set())
    result = tools["add_intent"](intents=[{"summary": f"direction {i}"} for i in range(5)])
    assert result == "rejected: batch limit is 4 intents"
    assert graph.list("intent") == []


def test_empty_and_command_intents_are_rejected(tmp_path, monkeypatch):
    loop, engine, task_id, graph, planner = _planner(tmp_path, monkeypatch)
    tools = planner._planner_toolset([], set())
    assert "empty intent" in tools["add_intent"]("")
    assert "exploration direction" in tools["add_intent"]("run action: ping 10.0.0.5")


def test_parent_ids_must_be_existing_facts_or_findings(tmp_path, monkeypatch):
    loop, engine, task_id, graph, planner = _planner(tmp_path, monkeypatch)
    fact = graph.add_node("fact", "port 445 open", state="done", meta={"confidence": "observed", "evidence": "nmap"})
    intent = graph.add_node("intent", "old direction", state="done")
    created: list = []
    tools = planner._planner_toolset(created, set())

    result = tools["add_intent"]("probe SMB signing", parent_ids=[fact.node_id, intent.node_id, 9999])
    assert "queued" in result
    assert created[0].meta["parent_ids"] == [fact.node_id]


def test_edited_batch_assets_are_validated(tmp_path, monkeypatch):
    loop, engine, task_id, graph, planner = _planner(tmp_path, monkeypatch)
    asset = engine.assets.insert("ip", "10.0.0.5", task_id=task_id)
    tools = planner._planner_toolset([], set())
    assert "queued" in tools["add_intent"]("probe SMB signing", asset_ids=[asset.asset_id, 9999])
    node = graph.list("intent")[0]
    assert node.meta["asset_ids"] == [asset.asset_id]

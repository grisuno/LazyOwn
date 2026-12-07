"""BDD for the worker-specific context view.

Given the same task graph,
When the worker asks for its prompt context,
Then it gets the single-intent view (no coverage/untested surface) plus
the cross-intent lead framing, while the planner keeps the coverage view.
"""

from __future__ import annotations

from modules.loop import paths as loop_paths


def _engine(tmp_path, monkeypatch):
    import modules.lazy_loop as loop
    from modules.loop import state_db

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    monkeypatch.setattr(loop, "_boundary_enabled", lambda: False)
    from modules.lazy_engine import LazyEngine

    return loop, LazyEngine()


def test_worker_view_drops_coverage_and_untested(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("map 10.0.0.5")["task_id"]
    engine.assets.insert("ip", "10.0.0.5", task_id=task_id)
    graph = loop.ExplorationGraph(task_id)
    graph.add_node("fact", "port 445 open", state="done")

    planner_view = loop.build_prompt_context(task_id, graph, engine.assets, engine.store)
    worker_view = loop.build_prompt_context(task_id, graph, engine.assets, engine.store, worker_view=True)

    assert "Coverage:" in planner_view
    assert "Untested surface:" in planner_view
    assert "Coverage:" not in worker_view
    assert "Untested surface:" not in worker_view
    assert "Divergence is good" in worker_view
    assert "port 445 open" in worker_view


def test_worker_view_keeps_goals_and_findings(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("prove the web bug")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    graph.add_node("goal", "confirm the SQLi", state="pending")
    graph.add_node("finding", "SQLi in id parameter", state="done", meta={"severity": "high"})

    text = loop.build_prompt_context(task_id, graph, engine.assets, engine.store, worker_view=True)
    assert "Goals:" in text
    assert "Findings:" in text
    assert "SQLi in id parameter" in text

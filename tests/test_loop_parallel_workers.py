"""BDD for the continuous parallel worker pool.

Given more pending intents than workers,
When a round runs,
Then every worker continuously claims the next intent until the frontier
drains, and multiple workers execute intents at the same time (LazyOwn-style
worker loops, not one batch per round).
"""

from __future__ import annotations

import threading
import time

from modules.loop import paths as loop_paths


def _engine(tmp_path, monkeypatch):
    import modules.lazy_loop as loop
    from modules.loop import state_db

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    monkeypatch.setattr(loop, "_LOOP_EXIT", threading.Event())
    from modules.lazy_engine import LazyEngine

    return loop, LazyEngine()


def _only_worker_stage(monkeypatch):
    import modules.orchestrator_config as oc

    monkeypatch.setattr(oc, "stage_enabled", lambda name: name == "workers")


def _add_intents(loop, task_id, count):
    graph = loop.ExplorationGraph(task_id)
    for index in range(count):
        graph.add_node("intent", f"probe target {index}", state="pending")


def _tracking_runner(delay=0.05):
    lock = threading.Lock()
    state = {"active": 0, "max": 0, "ids": []}

    def _run(worker, node, executor):
        with lock:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
            state["ids"].append(node.node_id)
        time.sleep(delay)
        with lock:
            state["active"] -= 1
        return {
            "intent_id": node.node_id,
            "worker": worker.name,
            "facts": 0,
            "assets": 0,
            "findings": 0,
            "state": "done",
        }

    return state, _run


def test_one_worker_drains_every_pending_intent(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    _only_worker_stage(monkeypatch)
    task_id = engine.create_task("parallel drain")["task_id"]
    _add_intents(loop, task_id, 3)
    state, runner = _tracking_runner(delay=0)
    monkeypatch.setattr(engine, "_run_worker_guarded", runner)
    summary = engine.run_round(task_id, workers=1, executor=lambda command: "")
    assert len(state["ids"]) == 3
    assert summary["executed"] == 3


def test_workers_execute_intents_concurrently(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    _only_worker_stage(monkeypatch)
    task_id = engine.create_task("parallel workers")["task_id"]
    _add_intents(loop, task_id, 6)
    state, runner = _tracking_runner(delay=1.0)
    monkeypatch.setattr(engine, "_run_worker_guarded", runner)
    assert engine.worker_cap >= 3
    summary = engine.run_round(task_id, workers=3, executor=lambda command: "")
    assert len(state["ids"]) == 6
    assert summary["executed"] == 6
    assert state["max"] >= 2


def test_adaptive_worker_budget_tracks_frontier_depth(tmp_path, monkeypatch):
    _loop, engine = _engine(tmp_path, monkeypatch)
    assert engine._adaptive_worker_budget(5, 2) == 2
    assert engine._adaptive_worker_budget(5, 0) == 1
    assert engine._adaptive_worker_budget(1, 10) == 1
    assert engine._adaptive_worker_budget(5, 10) <= engine.worker_cap

"""Dreamer candidate generation and review contract."""

from __future__ import annotations

import json

from modules.loop import paths as loop_paths


class _Pool:
    def __init__(self, reply: str):
        self.reply = reply
        self.calls = 0

    def members(self):
        return [{"member_id": "fake"}]

    def complete(self, *args, **kwargs):
        self.calls += 1
        return self.reply


def _engine(tmp_path, monkeypatch):
    import modules.lazy_loop as loop

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    from modules.loop import goal_agent

    monkeypatch.setattr(
        goal_agent,
        "decompose_with_agent",
        lambda goal, description="", **kwargs: goal_agent.GoalAgentResult(goals=[{"text": str(goal), "vulnclass": ""}]),
    )
    from modules.lazy_engine import LazyEngine

    return loop, LazyEngine()


def test_dreamer_generates_pending_candidates_and_writes_only_on_approval(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("dream 10.0.0.5")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    activity = loop.ActivityLog(task_id)
    source = graph.add_node("fact", "ssh open on 10.0.0.5", state="done")
    from modules.loop import dreamer

    pool = _Pool(
        json.dumps(
            {
                "candidates": [
                    {"kind": "candidate_fact", "text": "ssh is reachable", "citations": [f"fact:{source.node_id}"]}
                ]
            }
        )
    )
    monkeypatch.setattr(
        "modules.orchestrator_config.loop_intel_config", lambda name: {"enabled": True, "cooldown_sec": 300}
    )
    result = dreamer.reflect(task_id, graph, activity, pool=pool)
    assert result["status"] == "pending"
    batches = dreamer.list_batches(task_id, "pending")
    assert batches and batches[0]["candidates"][0]["text"] == "ssh is reachable"
    assert all(node.meta.get("origin") != "dreamer" for node in graph.list("fact"))
    again = dreamer.reflect(task_id, graph, activity, pool=pool)
    assert again["status"] == "cooldown"
    approved = dreamer.approve(task_id, batches[0]["id"], graph, activity)
    assert approved["status"] == "approved" and approved["written"]
    written = graph.get(approved["written"][0])
    assert written.meta["origin"] == "dreamer"
    assert written.meta["confidence"] == "inferred"
    assert dreamer.approve(task_id, batches[0]["id"], graph, activity)["status"] == "already"


def test_dreamer_drops_candidates_with_unknown_citations(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("dream invalid")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    activity = loop.ActivityLog(task_id)
    graph.add_node("fact", "one observed fact", state="done")
    from modules.loop import dreamer

    monkeypatch.setattr("modules.orchestrator_config.loop_intel_config", lambda name: {"enabled": True})
    pool = _Pool('{"candidates":[{"kind":"candidate_fact","text":"invented","citations":["fact:999"]}]}')
    result = dreamer.reflect(task_id, graph, activity, pool=pool)
    assert result["status"] == "no_candidates"


def test_dreamer_rejects_without_writing(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("dream reject")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    activity = loop.ActivityLog(task_id)
    source = graph.add_node("fact", "observed", state="done")
    from modules.loop import dreamer

    monkeypatch.setattr("modules.orchestrator_config.loop_intel_config", lambda name: {"enabled": True})
    pool = _Pool(
        json.dumps({"candidates": [{"kind": "advice", "text": "try smb", "citations": [f"fact:{source.node_id}"]}]})
    )
    result = dreamer.reflect(task_id, graph, activity, pool=pool)
    assert result["status"] == "pending", result
    batch_id = result["batch_id"]
    assert [row["id"] for row in dreamer.list_batches(task_id)] == [batch_id]
    assert dreamer.reject(task_id, batch_id)["status"] == "rejected"
    assert not [node for node in graph.list("intent") if node.meta.get("origin") == "dreamer"]

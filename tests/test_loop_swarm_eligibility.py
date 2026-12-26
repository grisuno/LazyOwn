"""Event eligibility: scout facts unlock dependent intents for swarm claims."""

from __future__ import annotations

from modules.loop import swarm
from modules.loop.state import Frontier
from modules.loop.swarm import SwarmClaimStore


def _graph_with_intent():
    import modules.lazy_loop as loop

    task = loop.TaskStore().create("swarm eligibility")
    graph = loop.ExplorationGraph(task.task_id)
    intent = graph.add_node(
        "intent",
        "lateral move to the file server",
        state="pending",
        meta={"requires": ["foothold", "creds"], "command": "crackmapexec smb 10.0.0.5", "target": "10.0.0.5"},
    )
    return graph, intent


def test_scout_fact_makes_dependent_intent_claimable(monkeypatch, tmp_path):
    import core.config as core_config

    monkeypatch.setattr(
        core_config,
        "load_payload",
        lambda *a, **k: {"orchestrator": {"swarm": {"enabled": True}}},
    )
    graph, intent = _graph_with_intent()
    store = SwarmClaimStore(graph.task_id)
    assert swarm.eligible_intents(graph) == []
    blocked = swarm.eligible_intents(graph, include_blocked=True)
    assert blocked and blocked[0]["missing"] == ["foothold", "creds"]
    assert Frontier(graph).pending() == []
    out = swarm.record_scout_fact(graph, "foothold: shell on 10.0.0.5", worker="scout-1")
    assert out["eligible"] == []
    out2 = swarm.record_scout_fact(graph, "creds: admin password captured", worker="scout-1")
    eligible = out2["eligible"]
    assert len(eligible) == 1
    assert eligible[0]["intent_id"] == str(intent.node_id)
    assert [n.node_id for n in Frontier(graph).pending()] == [intent.node_id]
    claimed = swarm.claim_eligible(graph, store, worker="exploit-1", role="codegen", now=1000.0)
    assert claimed is not None
    assert claimed["intent_id"] == str(intent.node_id)
    assert claimed["family"] == swarm.family_for("crackmapexec smb 10.0.0.5", "10.0.0.5")
    assert graph.list("intent")[0].node_id == intent.node_id
    assert len(graph.list("intent")) == 1


def test_frontier_gate_only_active_when_swarm_enabled(monkeypatch):
    import core.config as core_config

    graph, intent = _graph_with_intent()
    monkeypatch.setattr(core_config, "load_payload", lambda *a, **k: {})
    assert [n.node_id for n in Frontier(graph).pending()] == [intent.node_id]
    monkeypatch.setattr(
        core_config, "load_payload",
        lambda *a, **k: {"orchestrator": {"swarm": {"enabled": True}}},
    )
    assert Frontier(graph).pending() == []


def test_intent_without_requires_is_always_eligible():
    import modules.lazy_loop as loop

    task = loop.TaskStore().create("plain intent")
    graph = loop.ExplorationGraph(task.task_id)
    node = graph.add_node("intent", "scan web ports", state="pending")
    eligible = swarm.eligible_intents(graph)
    assert [row["intent_id"] for row in eligible] == [str(node.node_id)]
    assert swarm.intent_eligibility(node, []) == (True, [])


def test_claim_respects_target_filter_and_does_not_write_intents(monkeypatch):
    import core.config as core_config
    graph, intent = _graph_with_intent()
    monkeypatch.setattr(
        core_config,
        "load_payload",
        lambda *a, **k: {"orchestrator": {"swarm": {"enabled": True}}},
    )
    swarm.record_scout_fact(graph, "foothold")
    swarm.record_scout_fact(graph, "creds")
    store = SwarmClaimStore(graph.task_id)
    assert swarm.claim_eligible(graph, store, worker="w", target="10.0.0.99", now=1000.0) is None
    assert len(graph.list("intent")) == 1
    claimed = swarm.claim_eligible(graph, store, worker="w", target="10.0.0.5", now=1000.0)
    assert claimed is not None and claimed["target"] == "10.0.0.5"

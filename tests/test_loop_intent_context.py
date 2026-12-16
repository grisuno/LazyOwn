"""Tests for the intent context tool contract."""

from __future__ import annotations

import pytest

from modules.loop import intent_context, paths


@pytest.fixture()
def graph(tmp_path, monkeypatch):
    """Exploration graph on a scratch store."""
    from modules.loop.graph import ExplorationGraph

    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    return ExplorationGraph("t-ctx")


def test_references_bind_only_linked_evidence(graph):
    intent = graph.add_node("intent", "probe smb", state="running")
    fact = graph.add_node("fact", "445 open", state="done")
    finding = graph.add_node("finding", "ms17-010", state="done", meta={"severity": "critical", "ignored": "x"})
    child = graph.add_node("intent", "spawned", state="pending")
    graph.add_edge(intent.node_id, fact.node_id, "yields")
    graph.add_edge(intent.node_id, finding.node_id, "proves")
    graph.add_edge(intent.node_id, child.node_id, "spawns")

    data = intent_context.references(graph, intent.node_id)

    ids = [row["id"] for row in data["references"]]
    assert ids == [finding.node_id, fact.node_id]
    assert data["total"] == 2 and data["has_more"] is False
    assert data["references"][0]["meta"] == {"severity": "critical"}
    assert "data to validate" in data["instruction"]


def test_references_page_with_before_cursor(graph):
    intent = graph.add_node("intent", "probe", state="running")
    facts = [graph.add_node("fact", f"f{index}", state="done") for index in range(5)]
    for fact in facts:
        graph.add_edge(intent.node_id, fact.node_id, "yields")

    first = intent_context.references(graph, intent.node_id, limit=2)

    assert first["has_more"] is True
    assert len(first["references"]) == 2
    second = intent_context.references(graph, intent.node_id, before=first["next_before"], limit=2)
    assert second["references"][0]["id"] < first["next_before"]


def test_references_reject_non_intent(graph):
    fact = graph.add_node("fact", "not an intent", state="done")
    with pytest.raises(KeyError):
        intent_context.references(graph, fact.node_id)


def test_render_shows_linked_evidence(graph):
    intent = graph.add_node("intent", "probe", state="running")
    fact = graph.add_node("fact", "445 open on 10.0.0.5", state="done")
    graph.add_edge(intent.node_id, fact.node_id, "yields")

    block = intent_context.render(graph, intent.node_id)

    assert "Evidence explicitly handed to this intent" in block
    assert "445 open" in block
    assert intent_context.render(graph, intent.node_id, limit=0) != ""


def test_worker_prompt_hands_linked_evidence_to_intent(tmp_path, monkeypatch):
    import modules.lazy_loop as loop
    from modules.lazy_engine import LazyEngine
    from tests.test_lazy_agent import _sandbox, _worker

    _sandbox(tmp_path, monkeypatch)
    engine = LazyEngine()
    task_id = engine.create_task("ctx on 127.0.0.1")["task_id"]
    graph = loop.ExplorationGraph(task_id)
    intent = graph.add_node("intent", "probe smb", state="running")
    fact = graph.add_node("fact", "445 open", state="done")
    graph.add_edge(intent.node_id, fact.node_id, "yields")
    worker = _worker(loop, engine, task_id, graph)

    _stable, dynamic = worker._agent_system_segments(intent)

    assert any("445 open" in block for block in dynamic)

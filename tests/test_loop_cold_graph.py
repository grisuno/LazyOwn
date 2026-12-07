"""Tests for the pure cold-graph primitives."""

from __future__ import annotations

from types import SimpleNamespace

from modules.loop import cold_graph


def _node(node_id, kind, state="done", text="", meta=None):
    return SimpleNamespace(node_id=node_id, kind=kind, state=state, text=text or f"{kind}-{node_id}", meta=meta or {})


def _edge(src, dst):
    return SimpleNamespace(src=src, dst=dst)


def test_hot_set_keeps_live_intent_ancestors_and_children():
    nodes = [
        _node(1, "fact"),
        _node(2, "intent", state="running"),
        _node(3, "fact"),
        _node(4, "fact"),
    ]
    edges = [_edge(1, 2), _edge(2, 3)]
    hot = cold_graph.hot_set(nodes, edges)
    assert {1, 2, 3}.issubset(hot)
    assert 4 not in hot


def test_structural_cold_excludes_hot_and_digests():
    nodes = [_node(1, "fact"), _node(2, "fact"), _node(3, "fact", meta={"cold_digest": True})]
    cold = cold_graph.structural_cold(nodes, {1})
    assert cold == {2}


def test_signature_changes_with_content_version():
    versions = {1: 10, 2: 20}
    first = cold_graph.block_signature([1, 2], [9], versions)
    assert first == cold_graph.block_signature([2, 1], [9], versions)
    versions[2] = 21
    assert first != cold_graph.block_signature([1, 2], [9], versions)


def test_group_joins_siblings_under_same_parent():
    nodes = {1: _node(1, "intent"), 2: _node(2, "fact"), 3: _node(3, "fact")}
    edges = [_edge(1, 2), _edge(1, 3)]
    blocks = cold_graph.group({2, 3}, edges, nodes, min_members=2)
    assert blocks == [{"members": [2, 3], "anchors": [1]}]


def test_covered_members_reads_digest_meta():
    nodes = [_node(1, "fact", meta={"cold_digest": True, "members": [2, 3]})]
    assert cold_graph.covered_members(nodes) == {2, 3}

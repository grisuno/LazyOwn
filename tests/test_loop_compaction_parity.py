"""Parity: compactor delegation returns the same block shapes as the primitives."""

from __future__ import annotations

from modules.loop import cold_graph


def test_single_member_block_is_not_folded():
    nodes = {1: type("N", (), {"node_id": 1, "kind": "fact", "state": "done", "text": "x", "meta": {}})()}
    blocks = cold_graph.group({1}, [], nodes, min_members=2)
    assert blocks == []


def test_revived_member_is_not_covered_after_digest_drops_it():
    digest = type(
        "N",
        (),
        {"node_id": 1, "kind": "fact", "state": "done", "text": "d", "meta": {"cold_digest": True, "members": [2]}},
    )()
    assert cold_graph.covered_members([digest]) == {2}
    digest.meta["members"] = []
    assert cold_graph.covered_members([digest]) == set()

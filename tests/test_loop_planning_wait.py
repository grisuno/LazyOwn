"""Planner wait validation contracts."""

from __future__ import annotations

from modules.loop.graph import ExplorationNode
from modules.loop.planning_wait import validate


class _Graph:
    def __init__(self, nodes):
        self._nodes = {node.node_id: node for node in nodes}

    def get(self, node_id):
        return self._nodes.get(int(node_id))


def test_running_intent_and_evidence_backed_blocked_fact_are_valid():
    graph = _Graph(
        [
            ExplorationNode(node_id=1, kind="intent", text="probe", state="running"),
            ExplorationNode(node_id=2, kind="fact", text="blocked", state="blocked", meta={"evidence": "403"}),
        ]
    )
    assert validate(graph, [1, 2], "both paths wait", "new credentials") == ""


def test_reason_ids_and_revisit_condition_are_required():
    graph = _Graph([ExplorationNode(node_id=1, kind="intent", text="probe", state="open")])
    assert "needs a reason" in validate(graph, [1], "", "x")
    assert "at least one existing prerequisite id" in validate(graph, [], "waiting", "x")
    assert "revisit_condition" in validate(graph, [1], "waiting", "")


def test_done_intent_and_unproven_fact_are_refused():
    graph = _Graph(
        [
            ExplorationNode(node_id=1, kind="intent", text="probe", state="done"),
            ExplorationNode(node_id=2, kind="fact", text="idle", state="blocked"),
        ]
    )
    assert "not in play" in validate(graph, [1], "waiting", "x")
    assert "no captured evidence" in validate(graph, [2], "waiting", "x")


def test_findings_and_unknown_nodes_are_not_waitable():
    graph = _Graph([ExplorationNode(node_id=1, kind="finding", text="sqli", state="done")])
    assert "not a waitable" in validate(graph, [1], "waiting", "x")
    assert "does not exist" in validate(graph, [99], "waiting", "x")

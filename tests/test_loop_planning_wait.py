"""Planner wait validation contracts."""

from __future__ import annotations

from modules.loop.graph import ExplorationNode
from modules.loop.planning_wait import next_wake, validate


class _Graph:
    def __init__(self, nodes):
        self._nodes = {node.node_id: node for node in nodes}

    def get(self, node_id):
        return self._nodes.get(int(node_id))


def test_running_intent_and_evidenced_blocked_fact_are_valid():
    graph = _Graph(
        [
            ExplorationNode(node_id=1, kind="intent", text="probe", state="running"),
            ExplorationNode(
                node_id=2,
                kind="fact",
                text="blocked",
                state="blocked",
                meta={"evidence": "403", "revisit_condition": "new credentials"},
            ),
        ]
    )
    assert validate(graph, [1, 2], "both paths wait", "new credentials") == ""


def test_reason_ids_and_revisit_condition_are_required():
    graph = _Graph([ExplorationNode(node_id=1, kind="intent", text="probe", state="paused")])
    assert "needs a reason" in validate(graph, [1], "", "x")
    assert "at least one existing prerequisite id" in validate(graph, [], "waiting", "x")
    assert "revisit_condition" in validate(graph, [1], "waiting", "")


def test_ready_intent_needs_a_future_schedule():
    graph = _Graph([ExplorationNode(node_id=1, kind="intent", text="probe", state="open")])
    assert "ready to run" in validate(graph, [1], "waiting", "x", now=1000.0)
    scheduled = _Graph(
        [ExplorationNode(node_id=1, kind="intent", text="retry", state="open", meta={"not_before": 2000.0})]
    )
    assert validate(scheduled, [1], "waiting", "x", now=1000.0) == ""
    assert next_wake(scheduled, [1], now=1000.0).startswith("1970-01-01T00:33:20")
    assert "due" in validate(scheduled, [1], "waiting", "x", now=2000.0)


def test_duplicate_and_blocked_without_reason_are_refused():
    graph = _Graph(
        [
            ExplorationNode(node_id=1, kind="intent", text="probe", state="paused"),
            ExplorationNode(node_id=2, kind="intent", text="stalled", state="blocked"),
        ]
    )
    assert "duplicate prerequisite #1" in validate(graph, [1, 1], "waiting", "x")
    assert "without a recorded blocker reason" in validate(graph, [2], "waiting", "x")
    reasoned = _Graph(
        [ExplorationNode(node_id=1, kind="intent", text="stalled", state="blocked", meta={"reason": "lockout"})]
    )
    assert validate(reasoned, [1], "waiting", "x") == ""


def test_done_intent_and_unproven_fact_are_refused():
    graph = _Graph(
        [
            ExplorationNode(node_id=1, kind="intent", text="probe", state="done"),
            ExplorationNode(node_id=2, kind="fact", text="idle", state="blocked"),
            ExplorationNode(node_id=3, kind="fact", text="hollow", state="blocked", meta={"evidence": "403"}),
        ]
    )
    assert "not in play" in validate(graph, [1], "waiting", "x")
    assert "no captured evidence" in validate(graph, [2], "waiting", "x")
    assert "no revisit condition" in validate(graph, [3], "waiting", "x")


def test_findings_and_unknown_nodes_are_not_waitable():
    graph = _Graph([ExplorationNode(node_id=1, kind="finding", text="sqli", state="done")])
    assert "not a waitable" in validate(graph, [1], "waiting", "x")
    assert "does not exist" in validate(graph, [99], "waiting", "x")

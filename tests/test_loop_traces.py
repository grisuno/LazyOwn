"""Shared worker-trace tool contracts."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from modules.loop import traces


class _Activity:
    def __init__(self):
        self.calls = []

    def trace(self, intent_id, query="", step_id=0, limit=50):
        self.calls.append({"intent_id": intent_id, "query": query, "step_id": step_id, "limit": limit})
        if step_id:
            return {"intent_id": intent_id, "step": {"step": step_id, "text": f"step {step_id}"}, "total": 8}
        return {"intent_id": intent_id, "steps": [{"step": 1, "text": "one"}], "total": 8}


def test_trace_view_requires_an_intent():
    with pytest.raises(ValueError):
        traces.trace_view(_Activity(), 0)


def test_trace_view_summary_flow_forwards_the_query():
    activity = _Activity()
    view = traces.trace_view(activity, 7, q="password", limit=3)
    assert view["intent_id"] == 7
    assert activity.calls[-1] == {"intent_id": 7, "query": "password", "step_id": 0, "limit": 3}


def test_trace_view_caps_details_and_reports_omitted_ids():
    activity = _Activity()
    payload = traces.trace_view(activity, 7, step_ids=[3, 1, 3, 2, 4, 5, 6, 0, "x"])
    assert payload["returned_step_ids"] == [3, 1, 2, 4, 5]
    assert payload["omitted_step_ids"] == [6]
    assert "omitted ids" in payload["notice"]
    assert [call["step_id"] for call in activity.calls] == [3, 1, 2, 4, 5]


def test_executed_works_filters_states_keywords_and_cap():
    graph = SimpleNamespace(
        list=lambda kind: [
            SimpleNamespace(node_id=1, state="open", text="unstarted"),
            SimpleNamespace(node_id=2, state="running", text="probe ssh"),
            SimpleNamespace(node_id=3, state="done", text="probe http"),
            SimpleNamespace(node_id=4, state="blocked", text="ssh blocked"),
        ]
    )
    works = traces.executed_works(graph)["works"]
    assert [row["intent_id"] for row in works] == [2, 3, 4]
    filtered = traces.executed_works(graph, q="ssh")["works"]
    assert [row["intent_id"] for row in filtered] == [2, 4]
    capped = traces.executed_works(graph, limit=1)["works"]
    assert [row["intent_id"] for row in capped] == [2]


def test_compact_hits_keep_attribution_and_bound_output():
    hits = [{"intent_id": index, "step": 1, "worker": "w", "kind": "tool", "text": "x" * 400} for index in range(60)]
    compact = traces.compact_hits(hits, limit=2)
    assert [row["intent_id"] for row in compact] == [0, 1]
    assert len(compact[0]["text"]) == 240
    assert len(traces.compact_hits(hits)) == 20

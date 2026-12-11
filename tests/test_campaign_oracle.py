"""Unit tests for the bounded oracle-weight summary."""

from __future__ import annotations

from modules.campaign_oracle import summarize


def test_summarize_ranks_caps_and_parses():
    data = summarize(
        {
            "ctx-b": {"b": 2, "a": 3, "prior": "prior"},
            "ctx-a": {"x": "1.5", "bad": None},
        },
        {"epsilon": "0.05"},
        max_contexts=2,
        max_actions=2,
    )
    assert data["epsilon"] == 0.05
    assert [row["context"] for row in data["contexts"]] == ["ctx-a", "ctx-b"]
    assert data["contexts"][0]["actions"] == [["x", 1.5]]
    assert data["contexts"][1]["actions"] == [["a", 3.0], ["b", 2.0]]


def test_summarize_tolerates_garbage():
    assert summarize(None, None) == {"epsilon": None, "contexts": []}
    assert summarize({"c": "x"}, {})["contexts"] == []
    assert summarize({"c": {"a": True, "b": float("nan")}})["contexts"] == []
    assert summarize({"c": {}}, 0.1) == {"epsilon": 0.1, "contexts": []}

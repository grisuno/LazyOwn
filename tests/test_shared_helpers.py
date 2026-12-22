"""Contracts for shared JSON, filesystem and graph helpers."""

from __future__ import annotations

import json

import pytest

from core.json_value import scalar_present
from core.repo_tree import strip_git_traces
from modules import external_sync, nuclei_templates_sync, session_state, timeline_narrator
from modules.graph_rank import pagerank


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("text", True),
        ("   ", False),
        ("", False),
        (0, True),
        (False, True),
        (1.5, True),
        (["value"], True),
        ([], False),
        (["", "value"], False),
        ({"key": "value"}, False),
        (None, False),
    ],
)
def test_scalar_present(value, expected):
    assert scalar_present(value) is expected


def test_strip_git_traces_removes_directories_and_files(tmp_path):
    (tmp_path / "repo" / ".git" / "objects").mkdir(parents=True)
    (tmp_path / "repo" / "nested").mkdir()
    (tmp_path / "repo" / "nested" / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    (tmp_path / "repo" / "keep.txt").write_text("keep\n", encoding="utf-8")

    assert strip_git_traces(tmp_path) == 2
    assert not (tmp_path / "repo" / ".git").exists()
    assert not (tmp_path / "repo" / "nested" / ".git").exists()
    assert (tmp_path / "repo" / "keep.txt").read_text(encoding="utf-8") == "keep\n"
    assert external_sync.strip_git_traces is strip_git_traces
    assert nuclei_templates_sync.strip_git_traces is strip_git_traces


def test_pagerank_ranks_dangling_sink_above_source():
    ranks = pagerank(["source", "sink"], [("source", "sink")])
    assert set(ranks) == {"source", "sink"}
    assert ranks["sink"] > ranks["source"]
    assert sum(ranks.values()) == pytest.approx(1.0)
    assert pagerank([], [("source", "sink")]) == {}


def test_session_event_readers_share_tolerant_jsonl_loading(tmp_path, monkeypatch):
    events = tmp_path / "events.jsonl"
    events.write_text(
        "\n".join(
            [
                json.dumps({"id": 1}),
                "not-json",
                json.dumps([1, 2]),
                json.dumps({"id": 2}),
                json.dumps({"id": 3}),
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(session_state, "EVENTS_FILE", events)
    monkeypatch.setattr(timeline_narrator, "EVENTS_FILE", events)
    assert session_state._read_events(2) == [{"id": 2}, {"id": 3}]
    assert timeline_narrator._load_events(2) == [{"id": 2}, {"id": 3}]

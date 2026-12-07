"""Trigger merge and concurrency policy tests."""

from __future__ import annotations

from modules import loop_triggers


def test_merge_defaults_to_first_hit():
    assert loop_triggers.merge_mode({}) == "none"
    assert loop_triggers.apply_merge([{"id": 1}, {"id": 2}], "none") == [{"id": 1}]


def test_merge_by_task_keeps_first_per_task():
    hits = [{"id": 1, "task_id": "a"}, {"id": 2, "task_id": "a"}, {"id": 3, "task_id": "b"}]
    assert loop_triggers.apply_merge(hits, "by_task") == [hits[0], hits[2]]


def test_merge_all_keeps_every_hit():
    hits = [{"id": 1}, {"id": 2}]
    assert loop_triggers.apply_merge(hits, "all") == hits


def test_concurrency_is_serial_by_default_and_clamped():
    assert loop_triggers.concurrency_for({}) == {"mode": "serial", "max_parallel": 1}
    assert loop_triggers.concurrency_for({"concurrency": "parallel", "max_parallel": 8}) == {
        "mode": "parallel",
        "max_parallel": 8,
    }
    assert loop_triggers.concurrency_for({"concurrency": "parallel", "max_parallel": 0})["max_parallel"] == 1


def test_merge_hits_uses_each_trigger_policy():
    hits = [
        {"id": 1, "merge": "none", "kind": "interval"},
        {"id": 1, "merge": "none", "kind": "interval"},
        {"id": 2, "merge": "all", "kind": "service"},
        {"id": 3, "merge": "all", "kind": "service"},
        {"id": 4, "merge": "by_task", "task_id": "a"},
        {"id": 5, "merge": "by_task", "task_id": "a"},
    ]
    merged = loop_triggers.merge_hits(hits)
    assert [row["id"] for row in merged] == [1, 2, 3, 4]

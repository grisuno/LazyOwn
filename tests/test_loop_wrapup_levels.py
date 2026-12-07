"""BDD for two-level wrap-up semantics.

Given a terminal task status,
When the engine builds the wrap-up prompt,
Then a timed-out campaign gets the "stop planning, prove only" prompt,
while a per-run timeout keeps "the task continues, dump intents" - the
two vocabularies must never collapse.
"""

from __future__ import annotations


def test_task_settlement_reason_maps_terminal_statuses():
    from modules.lazy_loop import task_settlement_reason

    assert task_settlement_reason("timeout") == "task_timeout"
    assert task_settlement_reason("exhausted") == "task_final"
    assert task_settlement_reason("handoff") == "task_final"
    assert task_settlement_reason("failed") == "task_final"
    assert task_settlement_reason("") == "task_final"


def test_task_timeout_planner_forbids_new_intents():
    from modules.lazy_loop import settlement_prompt

    text = settlement_prompt("planner", "task_timeout")
    assert "Do NOT emit new intents" in text
    assert "prove_goal" in text


def test_per_run_planner_timeout_keeps_planning_alive():
    from modules.lazy_loop import settlement_prompt

    text = settlement_prompt("planner", "timeout")
    assert "the task continues" in text
    assert "add_intent" in text
    assert "Do NOT emit new intents" not in text


def test_task_timeout_worker_stops_probing():
    from modules.lazy_loop import settlement_prompt

    text = settlement_prompt("worker", "task_timeout")
    assert "Do not start any new command" in text
    assert "Flush every pending" in text


def test_per_run_worker_timeout_stops_tools_but_not_task():
    from modules.lazy_loop import settlement_prompt

    text = settlement_prompt("worker", "timeout")
    assert "for this run" in text
    assert "no new tool calls" in text


def test_terminal_fallback_eligible_covers_timeout_and_exhausted():
    from modules.lazy_loop import terminal_fallback_eligible

    assert terminal_fallback_eligible("running") is True
    assert terminal_fallback_eligible("timeout") is True
    assert terminal_fallback_eligible("exhausted") is True
    assert terminal_fallback_eligible("done") is False
    assert terminal_fallback_eligible("paused") is False
    assert terminal_fallback_eligible("handoff") is False

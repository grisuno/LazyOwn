"""Tests for settlement families and tool policy."""

from __future__ import annotations

from modules.loop import wrapup


def test_per_run_worker_disables_execution_tools():
    policy = wrapup.settlement("worker", "per_run")
    assert "run_command" in policy.disabled_tools
    assert "Bash" in policy.disabled_tools
    assert policy.max_turns > 0


def test_task_timeout_planner_disables_new_intents():
    policy = wrapup.settlement("planner", "task_timeout")
    assert "add_intent" in policy.disabled_tools
    assert "timeout" in policy.prompt.lower()


def test_unknown_family_defaults_to_per_run():
    assert wrapup.normalize_family("something") == "per_run"
    assert wrapup.normalize_family("task-timeout") == "task_timeout"


def test_settlement_turns_is_bounded():
    assert wrapup.settlement_turns("worker") == 10

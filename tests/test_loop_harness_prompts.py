"""Tests for the harness prompt catalogue."""

from __future__ import annotations

from modules.loop import harness_prompts


def test_planner_prompt_forbids_command_syntax():
    body = harness_prompts.render_default("planner", {"Goal": "own the lab"})
    assert "exploration" in body.lower()
    assert '"summary": "run action:' not in body
    assert "prove_goal" in body
    assert "add_intent" in body


def test_worker_prompt_requires_writeback():
    body = harness_prompts.render_default("worker")
    assert "record_fact" in body
    assert "report_finding" in body
    assert "insert_assets" in body


def test_goals_prompt_extracts_constraints_first():
    body = harness_prompts.render_default("goals")
    assert "set_constraints" in body
    assert body.index("set_constraints") < body.index("set_goals")


def test_override_wins_and_blank_falls_back():
    assert harness_prompts.resolve("planner", "custom body") == "custom body"
    assert "Hard floor" in harness_prompts.resolve("planner", "")


def test_override_with_unknown_variable_falls_back_to_default():
    assert "Hard floor" in harness_prompts.resolve("planner", "Use {{UnknownVar}} now", {})
    assert harness_prompts.resolve("planner", "Goal is {{Goal}}", {"Goal": "own the lab"}) == "Goal is own the lab"
    assert harness_prompts.resolve("planner", "Runtime {{Rhost}}", {"Rhost": "10.0.0.5"}) == "Runtime 10.0.0.5"


def test_artifact_tail_names_work_dir():
    tail = harness_prompts.artifact_tail("/tmp/work")
    assert "/tmp/work" in tail
    assert "Never write to /tmp" in tail


def test_wrapup_families_differ_for_planner():
    per_run = harness_prompts.wrapup_prompt("planner", "per_run")
    timeout = harness_prompts.wrapup_prompt("planner", "task_timeout")
    assert "budget" in per_run.lower()
    assert "timeout" in timeout.lower()
    assert per_run != timeout


def test_planner_prompt_fits_the_local_context_budget():
    from modules.loop import boundary

    body = harness_prompts.render_default("planner", {"Goal": "own the lab"})
    assert len(body) < 4000
    full = body + boundary.data_rules_tail(body) + harness_prompts.artifact_tail("/tmp/work")
    assert len(full) + len("Situation:\n") + 2800 < 8192 - 512

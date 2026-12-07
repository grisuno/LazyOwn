"""Tests for the worker lane contract."""

from __future__ import annotations

from modules.loop import worker_agent


def test_worker_lane_has_execution_and_write_tools():
    names = worker_agent.worker_lane_names()
    assert "run_command" in names
    assert "record_fact" in names
    assert "record_asset" in names
    assert "report_finding" in names


def test_narrow_removes_planning_tools():
    tools = {"run_command": object(), "add_intent": object(), "todo_write": object()}
    narrowed = worker_agent.narrow(tools)
    assert set(narrowed) == {"run_command"}


def test_settlement_removes_execution_tools():
    tools = {"run_command": object(), "record_fact": object(), "Bash": object()}
    settled = worker_agent.settlement_toolset(tools)
    assert "record_fact" in settled
    assert "run_command" not in settled
    assert "Bash" not in settled


def test_task_timeout_planner_settlement_has_no_new_intents():
    tools = {"add_intent": object(), "prove_goal": object()}
    settled = worker_agent.settlement_toolset(tools, "planner", "task_timeout")
    assert set(settled) == {"prove_goal"}


def test_write_counts_distinguish_explored_from_persisted():
    empty = worker_agent.WriteCounts()
    assert empty.persisted is False
    empty.add("facts")
    assert empty.persisted is True
    assert empty.as_dict() == {"facts": 1, "assets": 0, "findings": 0}


def test_terminal_state_mapping():
    assert worker_agent.terminal_state("max_turns") == "exhausted"
    assert worker_agent.terminal_state("model_error") == "blocked"


def test_narrow_specs_removes_planning_tools():
    specs = [{"name": "run_command"}, {"name": "add_intent"}, {"name": "todo_write"}]
    assert [spec["name"] for spec in worker_agent.narrow_specs(specs)] == ["run_command"]


def test_settlement_specs_removes_execution_tools():
    specs = [{"name": "run_command"}, {"name": "record_fact"}, {"name": "shell_send"}]
    names = [spec["name"] for spec in worker_agent.settlement_specs(specs)]
    assert names == ["record_fact"]

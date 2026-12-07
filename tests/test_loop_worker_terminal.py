"""Terminal state contract for the worker lane."""

from __future__ import annotations

from modules.loop import terminal_reason, worker_agent, wrapup


def test_budget_end_marks_exhausted_not_failed():
    assert worker_agent.terminal_state(terminal_reason.TerminalReason.MAX_TURNS) == "exhausted"
    assert worker_agent.terminal_state(terminal_reason.TerminalReason.TIMEOUT) == "exhausted"


def test_model_failure_marks_blocked():
    assert worker_agent.terminal_state("model_error") == "blocked"


def test_settlement_keeps_write_tools_for_the_flush():
    tools = {"run_command": object(), "record_fact": object(), "report_finding": object()}
    settled = worker_agent.settlement_toolset(tools)
    assert "record_fact" in settled
    assert "report_finding" in settled
    assert "run_command" not in settled


def test_worker_settlement_prompt_matches_family():
    per_run = wrapup.settlement("worker", "per_run").prompt
    timeout = wrapup.settlement("worker", "task_timeout").prompt
    assert per_run != timeout
    assert "timeout" in timeout.lower()

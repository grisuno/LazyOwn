"""Tests for typed terminal reasons."""

from __future__ import annotations

from modules.loop import terminal_reason as tr


def test_reason_to_intent_state_is_total():
    assert tr.reason_to_intent_state(tr.TerminalReason.COMPLETED) == "done"
    assert tr.reason_to_intent_state("max_turns") == "exhausted"
    assert tr.reason_to_intent_state("timeout") == "exhausted"
    assert tr.reason_to_intent_state("model_error") == "blocked"
    assert tr.reason_to_intent_state("hook_stopped") == "stopped"
    assert tr.reason_to_intent_state("garbage") == "blocked"


def test_budget_and_abort_classification():
    assert tr.is_budget_reason("max_turns") is True
    assert tr.is_budget_reason("completed") is False
    assert tr.is_abort_reason("aborted_tools") is True
    assert tr.is_abort_reason("timeout") is False


def test_fallback_summary_names_intent():
    text = tr.fallback_summary("max_turns", "test SMB signing")
    assert "turn budget" in text
    assert "test SMB signing" in text

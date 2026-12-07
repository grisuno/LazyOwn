"""Terminal guard: a settled task is never reopened by a late writer."""

from __future__ import annotations

from modules.loop import deadline


def test_late_writer_cannot_replace_terminal_state():
    state = "running"
    state = deadline.first_terminal(state, "done")
    assert state == "done"
    state = deadline.first_terminal(state, "timeout")
    assert state == "done"


def test_non_terminal_writer_passes_through():
    assert deadline.first_terminal("queued", "running") == "running"


def test_terminal_set_is_closed():
    for value in ("done", "failed", "timeout", "exhausted", "handoff"):
        assert deadline.is_terminal(value)

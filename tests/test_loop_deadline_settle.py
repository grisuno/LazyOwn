"""Tests for the task clock and settle guard."""

from __future__ import annotations

from modules.loop import deadline


def test_clock_expires_and_enters_grace():
    clock = deadline.TaskClock(started_at=100.0, timeout_sec=10.0, grace_sec=5.0)
    assert clock.expired(105.0) is False
    assert clock.expired(110.0) is True
    assert clock.in_grace(112.0) is True
    assert clock.in_grace(116.0) is False
    assert clock.remaining(108.0) == 2.0


def test_zero_timeout_never_expires():
    clock = deadline.TaskClock(started_at=0.0, timeout_sec=0.0)
    assert clock.expired(10**9) is False


def test_first_terminal_wins():
    assert deadline.first_terminal("done", "timeout") == "done"
    assert deadline.first_terminal("running", "handoff") == "handoff"
    assert deadline.is_terminal("exhausted") is True
    assert deadline.is_terminal("running") is False


def test_settle_plan_drains_inflight_then_hard_cancels():
    assert deadline.settle_plan(2)["action"] == "drain"
    assert deadline.settle_plan(0)["action"] == "hard_cancel"
    assert "FINAL ROUND" in deadline.final_directive()


def test_engine_settle_deadline_uses_first_terminal_and_emits_directive():
    from modules.lazy_loop import LazyLoopEngine

    class _Store:
        def __init__(self, status):
            self.status = status

        def get(self, _task_id):
            return {"status": self.status}

        def set_status(self, _task_id, status):
            self.status = status
            return True

    class _Activity:
        def __init__(self):
            self.rows = []

        def emit(self, worker, kind, text, **_kwargs):
            self.rows.append((worker, kind, text))

    engine = object.__new__(LazyLoopEngine)
    engine.store = _Store("running")
    engine._worker_pool = {0: object(), 1: object()}
    activity = _Activity()

    plan = engine._settle_deadline("task-1", activity)

    assert plan["action"] == "drain"
    assert engine.store.status == "timeout"
    assert [kind for _, kind, _ in activity.rows] == ["deadline", "settle"]
    assert "FINAL ROUND" in activity.rows[1][2]

    engine.store.status = "done"
    engine._settle_deadline("task-1", activity)
    assert engine.store.status == "done"

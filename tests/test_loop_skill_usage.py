"""Skill usage ledger and gap backlog contracts."""

from __future__ import annotations

from modules.loop import skill_usage


def _isolated(monkeypatch, tmp_path):
    import modules.loop.state_db as state_db

    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(skill_usage, "thread_connection", lambda db_path=None: state_db.thread_connection(db_path))


def test_hits_and_misses_are_metered_and_aggregated(monkeypatch, tmp_path):
    _isolated(monkeypatch, tmp_path)
    assert skill_usage.record("api-recon", agent="worker-1", task_id="t0001", intent_id=3, found=True)
    assert skill_usage.record("ghidra", agent="worker-1", task_id="t0001", intent_id=4, found=False)
    assert skill_usage.record("ghidra", agent="worker-2", task_id="t0002", intent_id=5, found=False)
    rows = skill_usage.rows(10)
    assert len(rows) == 3
    assert rows[0]["skill"] == "ghidra"
    gaps = skill_usage.gaps(10)
    assert gaps[0]["skill"] == "ghidra"
    by_agent = {row["agent"]: row["misses"] for row in gaps}
    assert by_agent == {"worker-1": 1, "worker-2": 1}
    assert skill_usage.summary() == {"calls": 3, "misses": 2}


def test_limits_are_clamped_and_empty_names_rejected(monkeypatch, tmp_path):
    _isolated(monkeypatch, tmp_path)
    assert skill_usage.record("   ") is False
    for index in range(5):
        assert skill_usage.record(f"skill-{index}", found=index % 2 == 0)
    assert len(skill_usage.rows(1)) == 1
    assert len(skill_usage.rows(0)) == 1
    assert len(skill_usage.rows(9999)) == 5


def test_metering_failure_never_raises(monkeypatch):
    def _broken(*_args, **_kwargs):
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(skill_usage, "thread_connection", _broken)
    assert skill_usage.record("api-recon", found=True) is False
    assert skill_usage.rows() == []
    assert skill_usage.gaps() == []
    assert skill_usage.summary() == {"calls": 0, "misses": 0}
    assert skill_usage.reset() == 0


def test_reset_clears_the_ledger(monkeypatch, tmp_path):
    _isolated(monkeypatch, tmp_path)
    skill_usage.record("api-recon", found=True)
    skill_usage.record("ghidra", found=False)
    assert skill_usage.reset() == 2
    assert skill_usage.summary() == {"calls": 0, "misses": 0}

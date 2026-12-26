"""Terminal task vocabulary and operator-kill exclusion from calibration/SFT."""

from __future__ import annotations

from modules.loop import model_feedback, vocabulary
from modules.loop import paths as loop_paths


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)


def test_terminal_task_states_constant_and_pre_round_gate(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    import modules.lazy_loop as loop
    from modules.lazy_engine import LazyEngine

    assert vocabulary.TERMINAL_TASK_STATES == ("done", "failed", "timeout", "exhausted", "handoff")
    assert loop.TERMINAL_TASK_STATES == vocabulary.TERMINAL_TASK_STATES
    engine = LazyEngine()
    for status in vocabulary.TERMINAL_TASK_STATES:
        task_id = engine.create_task(f"gate {status}")["task_id"]
        assert engine.store.set_status(task_id, status)
        assert engine._pre_round_gate(task_id) == status


def test_stop_task_marks_failed_killed(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    from modules.lazy_engine import LazyEngine

    engine = LazyEngine()
    task_id = engine.create_task("operator stop")["task_id"]
    assert engine.stop_task(task_id, "operator request") is True
    record = engine.store.get(task_id)
    assert record["status"] == "failed"
    assert record["runtime"]["abort_cause"] == "killed"
    assert engine.stop_task(task_id, "again") is True


def test_killed_resolution_excluded_from_calibration_and_member_summary(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    model_feedback.record_call(
        task_id="t-killed",
        lane="planner",
        member="m1",
        model="local",
        ok=True,
        prompt="p",
        reply="Confidence: 0.8",
    )
    model_feedback.record_call(
        task_id="t-normal",
        lane="planner",
        member="m1",
        model="local",
        ok=True,
        prompt="p2",
        reply="Confidence: 0.8",
    )
    model_feedback.resolve_task("t-killed", success=False, abort_cause="killed")
    model_feedback.resolve_task("t-normal", success=True, abort_cause="goal_met")
    records = model_feedback.decision_records()
    assert [row["task_id"] for row in records] == ["t-normal"]
    summary = model_feedback.member_summary()
    assert summary["m1"]["calls"] == 1
    resolved = model_feedback.resolved_calls()
    killed = [row for row in resolved if row["task_id"] == "t-killed"]
    assert killed and killed[0]["excluded"] is True


def test_model_gate_excludes_killed_and_export_sft_skips_them(tmp_path):
    from modules import model_gate

    rows = [
        {
            "id": "killed",
            "confidence": 0.9,
            "success": False,
            "abort_cause": "killed",
            "thought": "t",
            "action": "a",
            "actual_outcome": "o",
            "expected_outcome": "e",
        },
        {
            "id": "ok",
            "confidence": 0.8,
            "success": True,
            "thought": "t2",
            "action": "a2",
            "actual_outcome": "o2",
            "expected_outcome": "e2",
        },
    ]
    report = model_gate.calibration_report(rows)
    assert report.samples == 1
    assert report.positives == 1
    manifest = model_gate.export_sft(rows, tmp_path / "sft", val_ratio=0.0)
    assert manifest["total"] == 1
    assert model_gate.fit_platt(rows).get("samples") == 1

"""Loop stages fail soft but are always recorded, never silent."""

from __future__ import annotations

from types import SimpleNamespace

from modules.lazy_loop import LazyLoopEngine


def _engine() -> SimpleNamespace:
    return SimpleNamespace(_stage_records={})


def test_stage_success_is_recorded_ok():
    engine = _engine()
    assert LazyLoopEngine._run_stage(engine, "enrich", lambda: 7) == 7
    record = engine._stage_records["enrich"]
    assert record["status"] == "ok"
    assert record["stage"] == "enrich"
    assert record["ms"] >= 0.0


def test_stage_failure_returns_default_and_records_error():
    engine = _engine()

    def _boom():
        raise RuntimeError("network down")

    assert LazyLoopEngine._run_stage(engine, "enrich", _boom, default=0) == 0
    record = engine._stage_records["enrich"]
    assert record["status"] == "failed"
    assert "network down" in record["error"]


def test_stage_failure_does_not_propagate():
    engine = _engine()

    def _boom():
        raise ValueError("bad config")

    LazyLoopEngine._run_stage(engine, "compact", _boom, default={"triggered": ""})
    assert engine._stage_records["compact"]["status"] == "failed"


def test_stage_summary_is_a_timeline_activity_kind():
    from modules.loop_audit import TIMELINE_ACTIVITY_KINDS

    assert "stage_summary" in TIMELINE_ACTIVITY_KINDS

"""Tests for the APT campaign feedback loop."""

from __future__ import annotations

from modules import apt_feedback


def _row(persona="APT28", vendor="mde", ttd=10.0, detections=1, outcome="foothold"):
    return {
        "persona": persona,
        "edr_vendor": vendor,
        "ttd_sec": ttd,
        "detections": detections,
        "outcome": outcome,
        "wall_time": 100.0,
        "defender_actions": 5,
        "tokens": 1000,
        "ttp_precision": 0.5,
        "ttp_recall": 0.6,
    }


def test_epoch_curve_returns_summary():
    rows = [_row(), _row(persona="APT29", vendor="falcon", ttd=None)]
    result = apt_feedback.epoch_curve(rows)
    assert isinstance(result, dict)
    assert "epochs" in result or "rows" in result


def test_mutation_candidates_detected_vendor():
    rows = [_row(vendor="mde", ttd=10.0), _row(vendor="mde", ttd=None)]
    candidates = apt_feedback.mutation_candidates(rows, "mde")
    intents = {c["intent"] for c in candidates}
    assert "mutate" in intents
    assert "clean_target" in intents
    mutate = next(c for c in candidates if c["intent"] == "mutate")
    assert mutate["vendor"] == "mde"
    assert mutate["rows"] == 1


def test_mutation_candidates_clean_only():
    rows = [_row(vendor="falcon", ttd=None), _row(vendor="falcon", ttd=None)]
    candidates = apt_feedback.mutation_candidates(rows, "falcon")
    intents = {c["intent"] for c in candidates}
    assert "clean_target" in intents
    assert "mutate" not in intents


def test_mutation_candidates_filters_by_vendor():
    rows = [_row(vendor="mde"), _row(vendor="falcon")]
    candidates = apt_feedback.mutation_candidates(rows, "mde")
    assert all(c["vendor"] == "mde" for c in candidates)


def test_mutation_candidates_empty_when_vendor_absent():
    rows = [_row(vendor="mde")]
    assert apt_feedback.mutation_candidates(rows, "falcon") == []


def test_emit_campaign_complete_publishes(monkeypatch):
    monkeypatch.setattr(apt_feedback, "record", lambda event, sinks=None: {"event_bus": True})
    manifest = {
        "campaign_id": "camp_test",
        "goal": "sweep range",
        "target": "10.20.0.5",
        "entries": [{"task_id": "t0001"}],
        "manifest": "/tmp/x.json",
    }
    rows = [_row(), _row(persona="APT29", vendor="falcon", ttd=None)]
    result = apt_feedback.emit_campaign_complete(manifest, rows)
    assert result == {"event_bus": True}


def test_emit_campaign_complete_metadata(monkeypatch):
    captured = {}

    def fake_record(event, sinks=None):
        captured["event"] = event
        return {"event_bus": True}

    monkeypatch.setattr(apt_feedback, "record", fake_record)
    manifest = {"campaign_id": "camp_x", "goal": "g", "target": "t", "entries": [{"task_id": "t1"}]}
    rows = [_row(vendor="mde", ttd=10.0), _row(vendor="falcon", ttd=20.0), _row(vendor="sentinelone", ttd=None)]
    apt_feedback.emit_campaign_complete(manifest, rows)
    event = captured["event"]
    assert event.kind == "apt_matrix_complete"
    assert event.success is True
    meta = event.metadata
    assert meta["campaign_id"] == "camp_x"
    assert meta["rows"] == 3
    assert meta["detected"] == 2
    assert sorted(meta["edr_vendors"]) == ["falcon", "mde", "sentinelone"]
    assert meta["mean_ttd_sec"] == 15.0

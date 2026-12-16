"""Terminal-task lesson extraction modes."""

from __future__ import annotations

import json

from modules.loop import lessons


def _mode(monkeypatch, mode: str, enabled: bool = True):
    import modules.orchestrator_config as oc

    monkeypatch.setattr(oc, "loop_intel_config", lambda name: {"enabled": enabled, "mode": mode})


def test_mode_normalises_and_respects_enabled(monkeypatch):
    _mode(monkeypatch, "inject")
    assert lessons.mode() == "inject"
    _mode(monkeypatch, "bogus")
    assert lessons.mode() == lessons.DEFAULT_MODE
    _mode(monkeypatch, "inject", enabled=False)
    assert lessons.mode() == "off"


def test_off_mode_extracts_nothing(monkeypatch):
    _mode(monkeypatch, "off")
    called = []
    monkeypatch.setattr(lessons, "extract", lambda task: called.append(task) or [])
    result = lessons.record_task("t0001")
    assert result["mode"] == "off"
    assert called == []


def test_shadow_mode_extracts_and_persists(monkeypatch):
    _mode(monkeypatch, "shadow")
    row = {"id": "t0001:nmap:network", "lesson": "confirm reachability", "evidence_ref": "abc"}
    monkeypatch.setattr(lessons, "extract", lambda task: [row])
    written = []
    monkeypatch.setattr(lessons, "persist", lambda rows: written.extend(rows) or len(rows))
    result = lessons.record_task("t0001")
    assert result == {"task_id": "t0001", "mode": "shadow", "extracted": 1, "written": 1}
    assert written == [row]


def test_task_rows_filters_by_task_and_keeps_newest(monkeypatch):
    rows = [
        {"id": "t0001:a:1", "lesson": "one"},
        {"id": "t0002:b:1", "lesson": "other"},
        {"id": "t0001:c:1", "lesson": "two"},
    ]
    import modules.reference_corpus as rc

    monkeypatch.setattr(rc, "load_lessons", lambda root=None: rows)
    kept = lessons.task_rows("t0001", limit=1)
    assert [row["lesson"] for row in kept] == ["two"]


def test_payload_is_json_ready(monkeypatch):
    _mode(monkeypatch, "shadow")
    import modules.reference_corpus as rc

    monkeypatch.setattr(rc, "load_lessons", lambda root=None: [{"id": "t0001:x:y", "lesson": "l"}])
    payload = lessons.payload("t0001")
    assert payload["count"] == 1
    assert json.loads(lessons.render("t0001"))["lessons"][0]["lesson"] == "l"


def test_inject_mode_turns_on_prompt_lessons(monkeypatch):
    import modules.orchestrator_config as oc

    monkeypatch.setattr(oc, "loop_intel_config", lambda name: {"enabled": True, "mode": "inject"})
    monkeypatch.setattr(oc, "profile_config", lambda: {})
    monkeypatch.setattr(oc, "_section", lambda: {})
    assert oc.reference_corpus_config()["lessons_in_prompt"] is True

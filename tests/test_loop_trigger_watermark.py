"""ActivityLog monotonic ids and _drain_triggers cursor persistence."""

from __future__ import annotations

from modules.loop import paths as loop_paths


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)


def test_activity_records_have_monotonic_ids(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    import modules.lazy_loop as loop

    log = loop.ActivityLog("t0001")
    first = log.emit("worker-1", "result", "first", intent_id=1)
    second = log.emit("worker-1", "result", "second", intent_id=2)
    assert first["id"] >= 1
    assert second["id"] == first["id"] + 1


def test_second_drain_without_new_activity_returns_empty(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    import modules.lazy_loop as loop
    from modules.lazy_engine import LazyEngine

    engine = LazyEngine()
    task_id = engine.create_task("gain initial access on 127.0.0.1")["task_id"]
    log = loop.ActivityLog(task_id)
    log.emit("worker-1", "result", "worker done", intent_id=1)
    graph = loop.ExplorationGraph(task_id)
    first = engine._drain_triggers(task_id, graph)
    assert any(item["kind"] == "done" for item in first)
    watermark = int((engine.store.get(task_id) or {}).get("sched", {}).get("last_trigger", 0))
    assert watermark >= 1
    second = engine._drain_triggers(task_id, graph)
    assert second == []
    log.emit("worker-1", "result", "worker done again", intent_id=2)
    third = engine._drain_triggers(task_id, graph)
    assert len(third) == 1 and third[0]["intent"] == 2


def test_new_unknown_record_advances_cursor_without_trigger(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    import modules.lazy_loop as loop
    from modules.lazy_engine import LazyEngine

    engine = LazyEngine()
    task_id = engine.create_task("gain initial access on 127.0.0.1")["task_id"]
    log = loop.ActivityLog(task_id)
    record = log.emit("worker-1", "round", "no trigger kind", intent_id=0)
    graph = loop.ExplorationGraph(task_id)
    assert engine._drain_triggers(task_id, graph) == []
    assert int((engine.store.get(task_id) or {}).get("sched", {}).get("last_trigger", 0)) == record["id"]

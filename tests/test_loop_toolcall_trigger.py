"""BDD for precise tool-call triggers.

Given a trigger that selects specific tools,
When new tool-call activity lands,
Then the fired row carries the tool name plus bounded input/output for
exactly those calls, advances the watermark and never re-fires old rows.
"""

from __future__ import annotations


def _env(tmp_path, monkeypatch):
    import modules.lazy_loop as loop
    from modules.loop import paths

    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    task = loop.TaskStore().create("toolcall trigger test")
    return loop, task.task_id, loop.ActivityLog(task.task_id)


def test_activity_count_and_since_watermark(tmp_path, monkeypatch):
    loop, task_id, activity = _env(tmp_path, monkeypatch)
    assert activity.count() == 0
    activity.emit("worker-1", "tool", "[allow] nmap -sT 10.0.0.5", intent_id=1)
    activity.emit("worker-1", "result", "22/tcp open ssh", intent_id=1)
    assert activity.count() == 2
    fresh = activity.since(0, limit=10)
    assert [row["kind"] for row in fresh] == ["tool", "result"]
    assert activity.since(2) == []
    rows, total = activity.since_marker(1, limit=10)
    assert total == 2
    assert [row["kind"] for row in rows] == ["result"]


def test_toolcall_trigger_carries_input_and_output(tmp_path, monkeypatch):
    from modules.loop_triggers import TriggerStore

    loop, task_id, activity = _env(tmp_path, monkeypatch)
    activity.emit("worker-1", "tool", "[allow] nmap -sT 10.0.0.5", intent_id=7)
    activity.emit("worker-1", "result", "22/tcp open ssh", intent_id=7)
    store = TriggerStore(task_id)
    store.add("toolcall", arg="bash")
    fired = store.due(task_id, None, activity)
    assert len(fired) == 1
    row = fired[0]
    assert row["kind"] == "toolcall"
    assert row["tools"] == ["bash"]
    call = row["calls"][0]
    assert call["tool"] == "bash"
    assert "nmap -sT" in call["input"]
    assert "22/tcp open ssh" in call["output"]
    assert call["intent"] == 7
    # Watermark advanced: the same rows never re-fire.
    assert store.due(task_id, None, activity) == []


def test_toolcall_trigger_filters_by_tool_name(tmp_path, monkeypatch):
    from modules.loop_triggers import TriggerStore

    loop, task_id, activity = _env(tmp_path, monkeypatch)
    activity.emit("worker", "agent-tool", "read_file: /etc/passwd", intent_id=2)
    activity.emit("worker-1", "tool", "[allow] curl http://x", intent_id=3)
    store = TriggerStore(task_id)
    store.add("toolcall", arg="read_file")
    fired = store.due(task_id, None, activity)
    assert len(fired) == 1
    assert fired[0]["calls"][0]["tool"] == "read_file"
    assert "passwd" in fired[0]["calls"][0]["input"]


def test_toolcall_trigger_ignores_non_tool_activity(tmp_path, monkeypatch):
    from modules.loop_triggers import TriggerStore

    loop, task_id, activity = _env(tmp_path, monkeypatch)
    activity.emit("planner", "intent", "#1 probe the web tier", intent_id=1)
    store = TriggerStore(task_id)
    store.add("toolcall")
    assert store.due(task_id, None, activity) == []

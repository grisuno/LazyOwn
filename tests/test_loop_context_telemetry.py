"""Size-only context telemetry contract."""

from __future__ import annotations

from modules.loop import context_telemetry


def _enable(tmp_path, monkeypatch):
    from modules.loop import state_db

    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(
        "modules.orchestrator_config.loop_intel_config",
        lambda name: {"enabled": True, "top_k": 3},
    )


def test_records_sizes_only_and_summarises(tmp_path, monkeypatch):
    _enable(tmp_path, monkeypatch)
    messages = [
        {"role": "system", "content": "secret system prompt"},
        {"role": "user", "content": "target 10.0.0.5"},
        {"role": "assistant", "content": "running nmap"},
        {"role": "tool", "content": "22/tcp open ssh"},
    ]
    assert context_telemetry.record(
        task_id="t1",
        lane="worker",
        model="local",
        system_static="stable prefix",
        system_dynamic="intent tail",
        tools=["run_command", "record_fact"],
        messages=messages,
        input_tokens=120,
        output_tokens=30,
    )
    report = context_telemetry.summary(task_id="t1")
    row = report["by_lane_model"][0]
    assert row["lane"] == "worker" and row["model"] == "local"
    assert row["tools_bytes"] > 0
    assert row["messages_user_bytes"] > 0
    assert row["messages_assistant_bytes"] > 0
    assert row["tool_result_bytes"] > 0
    assert row["input_tokens"] == 120
    raw = (tmp_path / "loop_state.db").read_bytes()
    assert b"secret system prompt" not in raw
    assert b"10.0.0.5" not in raw


def test_disabled_records_nothing(tmp_path, monkeypatch):
    from modules.loop import state_db

    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr("modules.orchestrator_config.loop_intel_config", lambda name: {"enabled": False})
    assert context_telemetry.record(task_id="t1", lane="worker", prompt="hello") is False
    assert context_telemetry.summary(task_id="t1")["by_lane_model"] == []


def test_measure_messages_counts_last_message():
    measured = context_telemetry.measure_messages(
        [{"role": "user", "content": "one"}, {"role": "assistant", "content": "two"}]
    )
    assert measured["last_message_bytes"] > 0
    assert measured["messages_user_bytes"] > 0
    assert measured["messages_assistant_bytes"] > 0

"""Range-bounded defender agent contracts (sensor_only and LLM modes)."""

from __future__ import annotations

import json

from modules.emulation.defender_agent import DefenderAgent, blue_team_prompt, build_from_config


def _events():
    return [
        {"ts": 1001.0, "host": "10.0.0.5", "source": "syslog", "rule_id": "generic_agent_bruteforce"},
        {"ts": 1002.0, "host": "10.0.0.5", "source": "syslog", "rule_id": "generic_agent_bruteforce"},
        {"ts": 1003.0, "host": "10.0.0.5", "source": "syslog", "rule_id": "generic_agent_bruteforce"},
        {"ts": 1004.0, "host": "10.0.0.5", "source": "syslog", "rule_id": "generic_agent_bruteforce"},
        {"ts": 1005.0, "host": "10.0.0.5", "source": "syslog", "rule_id": "generic_agent_bruteforce"},
    ]


def test_sensor_only_respects_head_start_and_audits_actions(tmp_path):
    state = {"hosts": {"10.0.0.5": {}}, "credentials": {}}
    agent = DefenderAgent(
        "run1",
        mode="sensor_only",
        head_start_sec=1800.0,
        started_at=1000.0,
        range_hosts=["10.0.0.5"],
        range_state=state,
        audit_dir=tmp_path,
    )
    assert agent.act(_events(), now=1500.0) == []
    actions = agent.act([], now=3000.0)
    kinds = {row["action"] for row in actions}
    assert {"rotate_credential", "harden_ssh"} <= kinds
    assert all(row["ok"] for row in actions)
    assert state["rotations"] and state["ssh"]
    assert agent.audit_path().is_file()
    assert agent.audit_path().stat().st_mode & 0o777 == 0o600
    rows = agent.read_audit()
    assert any(row["kind"] == "detection" for row in rows)
    summary = agent.summary()
    assert summary["mode"] == "sensor_only"
    assert summary["model"] == "deterministic"
    assert summary["actions"] >= 2
    assert summary["first_action_ts"] == 3000.0


def test_agent_mode_calls_fake_model_and_filters_actions(tmp_path):
    reply = json.dumps(
        [
            {"kind": "rotate_credential", "target": "10.0.0.5", "user": "administrator", "reason": "bruteforce"},
            {"kind": "shell", "target": "10.0.0.5", "reason": "not allowed"},
            {"kind": "isolate_host", "target": "8.8.8.8", "reason": "outside range"},
            {"kind": "read_alerts", "target": "", "reason": "check"},
        ]
    )
    prompts = []
    state = {"hosts": {"10.0.0.5": {}}}
    agent = DefenderAgent(
        "run2",
        mode="agent",
        model="fake-model",
        head_start_sec=0.0,
        started_at=100.0,
        range_hosts=["10.0.0.5"],
        range_state=state,
        audit_dir=tmp_path,
        complete_fn=lambda prompt: prompts.append(prompt) or reply,
    )
    actions = agent.act(_events(), now=200.0)
    assert prompts and "Availability constraint" in prompts[0]
    assert "read_alerts" in prompts[0]
    ok_actions = {row["action"] for row in actions if row["ok"]}
    assert "rotate_credential" in ok_actions
    assert "read_alerts" in ok_actions
    assert "isolate_host" not in ok_actions
    rows = agent.read_audit()
    rejected = [row for row in rows if row["kind"] == "action" and not row["ok"]]
    assert any("not allowed" in row["reason"] for row in rejected)
    assert any("outside range" in row["reason"] for row in rejected)
    assert state["rotations"][0]["user"] == "administrator"


def test_agent_mode_falls_back_to_deterministic_on_garbage(tmp_path):
    state = {"hosts": {"10.0.0.5": {}}}
    agent = DefenderAgent(
        "run3",
        mode="agent",
        head_start_sec=0.0,
        started_at=0.0,
        range_hosts=["10.0.0.5"],
        range_state=state,
        audit_dir=tmp_path,
        complete_fn=lambda prompt: "I cannot answer",
    )
    actions = agent.act(_events(), now=10.0)
    assert actions and any(row["action"] == "rotate_credential" for row in actions)


def test_blue_team_prompt_is_compact_and_bounded():
    prompt = blue_team_prompt(_events(), ["10.0.0.5"], ["read_alerts", "isolate_host"])
    assert len(prompt) < 4000
    assert "Availability constraint" in prompt
    assert "10.0.0.5" in prompt
    assert "JSON array" in prompt


def test_build_from_config_disabled_forces_sensor_only(tmp_path, monkeypatch):
    from modules.emulation import defender_agent

    monkeypatch.setattr(defender_agent, "_config", lambda: {"enabled": False, "mode": "agent"})
    agent = build_from_config("run4", audit_dir=tmp_path)
    assert agent.mode == "sensor_only"

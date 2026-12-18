"""Tests for loop worker action helpers and their text-tool protocol."""

from __future__ import annotations

import json

import pytest

from modules.loop import action_tools, paths
from modules.loop import worker_agentic as wa


@pytest.fixture()
def store(tmp_path):
    with paths.store_dir_override(tmp_path):
        yield tmp_path


@pytest.fixture()
def payload_store(monkeypatch):
    store = {"payload": {"rhost": "127.0.0.1"}}

    def _load(target=None):
        return dict(store["payload"])

    def _save(data, target=None):
        store["payload"] = dict(data)

    import core.config

    monkeypatch.setattr(core.config, "load_payload", _load)
    monkeypatch.setattr(core.config, "save_payload", _save)
    import modules.orchestrator_config as config

    config.reload()
    yield store
    config.reload()


def test_extract_and_capture_flags_deduplicates_and_records(store):
    text = "found flag{alpha_12345}, again flag{alpha_12345} and HTB{second_one}."
    assert action_tools.extract_flags(text) == ["flag{alpha_12345}", "HTB{second_one}"]
    first = action_tools.capture_flag(task_id="t1", text=text, source="nmap")
    assert first["count"] == 2 and first["recorded"] == 2
    second = action_tools.capture_flag(task_id="t1", text=text, source="nmap")
    assert second["count"] == 2 and second["recorded"] == 0
    rows = action_tools.list_flags(task_id="t1")
    assert rows["count"] == 2
    assert {row["flag"] for row in rows["flags"]} == {"flag{alpha_12345}", "HTB{second_one}"}


def test_record_and_list_experiments_roundtrip(store):
    row = action_tools.record_experiment(
        "SMB signing bypass",
        hypothesis="signing disabled",
        outcome="signed=false",
        metric="1 host",
        notes="lab",
        status="done",
        task_id="t1",
    )
    assert row["id"].startswith("exp_")
    listed = action_tools.list_experiments(task_id="t1")
    assert listed["count"] == 1
    assert listed["experiments"][0]["name"] == "SMB signing bypass"
    assert action_tools.list_experiments(task_id="other")["count"] == 0
    with pytest.raises(ValueError):
        action_tools.record_experiment("")
    with pytest.raises(ValueError):
        action_tools.record_experiment("x", status="bogus")


def test_install_plan_allowlist_and_no_execution(monkeypatch):
    monkeypatch.setattr("modules.lazy_installer.installer_enabled", lambda: True)
    monkeypatch.setattr("modules.auto_registry.binary_available", lambda name: False)
    plan = action_tools.install_plan("ffuf")
    assert plan["allowed"] is True and plan["installer_enabled"] is True
    assert plan["recipe"]
    assert action_tools.install_plan("made-up-tool")["allowed"] is False


def test_pivot_open_status_close_roundtrip(tmp_path, monkeypatch):
    import modules.auto_pivot as auto_pivot

    monkeypatch.setattr(auto_pivot, "SESSIONS_DIR", tmp_path)
    opened = action_tools.pivot_open("192.168.56.20", access_type="ssh", credential_id="c1", hostname="pivot")
    assert opened["ip"] == "192.168.56.20" and opened["status"] == "active"
    status = action_tools.pivot_status()
    assert status["count"] == 1 and status["nodes"][0]["hostname"] == "pivot"
    closed = action_tools.pivot_close("192.168.56.20")
    assert closed["removed"] is True
    assert action_tools.pivot_status()["count"] == 0
    with pytest.raises(ValueError):
        action_tools.pivot_open("not-an-ip")
    with pytest.raises(ValueError):
        action_tools.pivot_open("192.168.56.20", access_type="bogus")


def test_beacon_status_reads_history_from_sessions(tmp_path, monkeypatch):
    from modules import beacon_history

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    path = sessions / "beacon_host.records.jsonl"
    path.write_text(
        json.dumps({"timestamp": "2026-01-01T00:00:00Z", "command": "whoami", "output": "root", "hostname": "h", "user": "u"})
        + "\n"
        + json.dumps({"timestamp": "2026-01-01T00:01:00Z", "command": "id", "output": "uid=0", "hostname": "h", "user": "u"})
        + "\n",
        encoding="utf-8",
    )
    original = beacon_history.BeaconHistoryConfig
    monkeypatch.setattr(beacon_history, "BeaconHistoryConfig", lambda: original(base_dir=tmp_path))
    one = action_tools.beacon_status("beacon_host", limit=5)
    assert one["count"] == 2 and one["records"][-1]["command"] == "id"
    all_clients = action_tools.beacon_status(limit=5)
    assert all_clients["count"] == 1 and all_clients["clients"][0]["client_id"] == "beacon_host"


def test_enqueue_beacon_command_respects_preflight_and_queues(monkeypatch):
    seen = []
    monkeypatch.setattr("modules.beacon_loop.queue_beacon_command", lambda cid, cmd: seen.append((cid, cmd)) or True)
    blocked = action_tools.enqueue_beacon_command("beacon_x", "rm -rf /", preflight=lambda cmd: "denied")
    assert blocked["queued"] is False and blocked["reason"] == "denied"
    assert seen == []
    ok = action_tools.enqueue_beacon_command("beacon_x", "whoami", preflight=lambda cmd: "")
    assert ok["queued"] is True and seen == [("beacon_x", "whoami")]
    assert action_tools.enqueue_beacon_command("", "id")["queued"] is False
    assert action_tools.enqueue_beacon_command("beacon_x", "")["queued"] is False


def test_deploy_beacon_wrapper_gates_and_passes_resolved_args(tmp_path, monkeypatch):
    from modules import lazy_handoff

    calls = []
    monkeypatch.setattr(lazy_handoff, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(lazy_handoff, "handoff_enabled", lambda: True)
    monkeypatch.setattr(lazy_handoff, "already_handed_off", lambda host, directory: False)
    monkeypatch.setattr(
        lazy_handoff,
        "maybe_beacon_handoff",
        lambda host, **kwargs: calls.append((host, kwargs)) or True,
    )
    result = action_tools.deploy_beacon("10.0.0.5", task_id="t1", source="worker")
    assert result == {"started": True, "target": "10.0.0.5", "reason": ""}
    host, kwargs = calls[0]
    assert host == "10.0.0.5"
    assert kwargs["task_id"] == "t1" and kwargs["source"] == "worker"
    assert kwargs["sessions_dir"] == tmp_path
    assert kwargs["wait_s"] == float(lazy_handoff.DEFAULT_DEPLOY_WAIT_S)
    assert kwargs["rounds"] == int(lazy_handoff.DEFAULT_ROUNDS)


def test_deploy_beacon_wrapper_skips_disabled_already_and_invalid(tmp_path, monkeypatch):
    from modules import lazy_handoff

    monkeypatch.setattr(lazy_handoff, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(lazy_handoff, "handoff_enabled", lambda: False)
    disabled = action_tools.deploy_beacon("10.0.0.5")
    assert disabled["started"] is False and "disabled" in disabled["reason"]
    monkeypatch.setattr(lazy_handoff, "handoff_enabled", lambda: True)
    monkeypatch.setattr(lazy_handoff, "already_handed_off", lambda host, directory: True)
    already = action_tools.deploy_beacon("10.0.0.5")
    assert already["started"] is False and "already" in already["reason"]
    invalid = action_tools.deploy_beacon("bad host")
    assert invalid["started"] is False and "invalid" in invalid["reason"]
    empty = action_tools.deploy_beacon("")
    assert empty["started"] is False and "invalid" in empty["reason"]


def test_deploy_beacon_wrapper_reports_starter_failure(tmp_path, monkeypatch):
    from modules import lazy_handoff

    monkeypatch.setattr(lazy_handoff, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(lazy_handoff, "handoff_enabled", lambda: True)
    monkeypatch.setattr(lazy_handoff, "already_handed_off", lambda host, directory: False)
    monkeypatch.setattr(lazy_handoff, "maybe_beacon_handoff", lambda host, **kwargs: False)
    result = action_tools.deploy_beacon("10.0.0.5")
    assert result["started"] is False and "not started" in result["reason"]


class _DeployWorker(wa.WorkerAgenticMixin):
    name = "worker-1"
    task_id = "t0001"

    def __init__(self, target="10.0.0.5", allowed=True, refusal=""):
        self.activity_rows = []
        self.scope_checks = []
        self.preflight_calls = []
        self._target = target
        self._allowed = allowed
        self._refusal = refusal

        class _Activity:
            def __init__(self, rows):
                self.rows = rows

            def emit(self, worker, kind, text, intent_id=0, tool_use_id=""):
                self.rows.append({"worker": worker, "kind": kind, "text": text, "intent_id": intent_id})

        self.activity = _Activity(self.activity_rows)

    def _target_for(self, intent):
        return self._target

    def _scope_allows_target(self, target):
        self.scope_checks.append(target)
        return self._allowed

    def _remote_command_preflight(self, intent, command):
        self.preflight_calls.append(command)
        return self._refusal


class _DeployIntent:
    node_id = 9


def test_worker_beacon_deploy_uses_preflight_and_action(monkeypatch):
    worker = _DeployWorker()
    seen = []
    monkeypatch.setattr(
        action_tools,
        "deploy_beacon",
        lambda host, **kwargs: seen.append((host, kwargs)) or {"started": True, "target": host, "reason": ""},
    )
    result = worker._beacon_deploy(_DeployIntent())
    assert result["started"] is True
    assert worker.scope_checks == ["10.0.0.5"]
    assert worker.preflight_calls == ["beacon_deploy 10.0.0.5"]
    host, kwargs = seen[0]
    assert host == "10.0.0.5" and kwargs["task_id"] == "t0001"
    assert worker.activity_rows[0]["kind"] == "beacon-deploy"


def test_worker_beacon_deploy_blocks_scope_and_preflight(monkeypatch):
    seen = []
    monkeypatch.setattr(action_tools, "deploy_beacon", lambda *a, **k: seen.append((a, k)) or {})
    blocked = _DeployWorker(allowed=False)._beacon_deploy(_DeployIntent())
    assert blocked["started"] is False and "scope" in blocked["reason"]
    assert seen == []
    refused = _DeployWorker(refusal="[SYSTEM] blocked by guard: denied")._beacon_deploy(_DeployIntent())
    assert refused["started"] is False and "guard" in refused["reason"]
    assert seen == []
    assert _DeployWorker(target="")._beacon_deploy(_DeployIntent())["reason"] == "target required"
    assert "invalid" in _DeployWorker(target="bad host")._beacon_deploy(_DeployIntent())["reason"]


def _bind_rows(monkeypatch, rows):
    monkeypatch.setattr("modules.chain_registry.scan_all", lambda *a, **k: list(rows))
    import modules.chain_match as chain_match

    chain_match.reset_cache()


def test_skill_plan_returns_enabled_packs_and_proposal(monkeypatch, payload_store):
    rows = [
        {"name": "apt_web_panda", "enabled": True, "valid": True, "tags": ["web", "http"], "platforms": ["linux"]},
        {"name": "apt_lateral_movement", "enabled": True, "valid": True, "tags": ["lateral", "pivot"], "platforms": []},
    ]
    _bind_rows(monkeypatch, rows)
    plan = action_tools.skill_plan(phase="exploit", target="10.0.0.5", service="http", goal="web")
    assert plan["schema"] == action_tools.SKILL_PLAN_SCHEMA
    assert plan["proposals"]
    assert plan["proposals"][0]["skill"] == "web"
    assert plan["proposals"][0]["command"] == "apt_chain apt_web_panda 10.0.0.5"
    assert all(item["skill"] != "pivot" for item in plan["proposals"])
    recon = action_tools.skill_plan(phase="recon", target="10.0.0.5", service="http", goal="web")
    assert all(pack["skill"] != "pivot" for pack in recon["packs"])


def test_text_tool_protocol_parses_action_tool_calls():
    assert wa._parse_text_tool('{"tool": "skill_plan", "phase": "exploit"}')["tool"] == "skill_plan"
    exp = wa._parse_text_tool('{"tool": "experiment_record", "name": "x", "status": "running"}')
    assert exp["tool"] == "experiment_record" and exp["status"] == "running"
    flag = wa._parse_text_tool('{"tool": "capture_flag", "text": "flag{abc_def}"}')
    assert flag["tool"] == "capture_flag" and flag["text"] == "flag{abc_def}"
    install = wa._parse_text_tool('{"tool": "install_tool", "name": "ffuf"}')
    assert install == {"tool": "install_tool", "tool_name": "ffuf"}
    pivot = wa._parse_text_tool('{"tool": "pivot_open", "ip": "10.0.0.9", "access_type": "chisel"}')
    assert pivot["tool"] == "pivot_open" and pivot["access_type"] == "chisel"
    beacon = wa._parse_text_tool('{"tool": "beacon_task", "client_id": "b1", "command": "whoami"}')
    assert beacon["tool"] == "beacon_task" and beacon["command"] == "whoami"
    assert wa._parse_text_tool('{"tool": "beacon_task", "client_id": "b1"}') is None
    deploy = wa._parse_text_tool('{"tool": "beacon_deploy", "target": "10.0.0.5", "wait_s": 5, "rounds": 2}')
    assert deploy == {"tool": "beacon_deploy", "target": "10.0.0.5", "wait_s": 5.0, "rounds": 2}
    default_deploy = wa._parse_text_tool('{"tool": "deploy_beacon"}')
    assert default_deploy == {"tool": "beacon_deploy", "target": "", "wait_s": 0.0, "rounds": 0}

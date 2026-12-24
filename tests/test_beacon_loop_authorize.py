"""Beacon loop plans pass the same authorization gate as chain steps."""

from __future__ import annotations

import json

from modules.beacon_loop import filter_authorized


def test_none_authorizer_fails_closed():
    approved, refusals = filter_authorized(["id", "uname -a"], None)
    assert approved == []
    assert len(refusals) == 2
    assert all("authorization unavailable" in reason for _command, reason in refusals)


def test_refused_commands_are_dropped_and_reported():
    def _authorize(command: str) -> str:
        return "scope denied: 10.9.9.9" if "10.9.9.9" in command else ""

    approved, refusals = filter_authorized(["curl http://10.9.9.9/x", "id"], _authorize)
    assert approved == ["id"]
    assert refusals == [("curl http://10.9.9.9/x", "scope denied: 10.9.9.9")]


def test_authorization_error_fails_closed():
    def _broken(_command: str) -> str:
        raise RuntimeError("policy store unreadable")

    approved, refusals = filter_authorized(["id"], _broken)
    assert approved == []
    assert refusals and refusals[0][0] == "id"
    assert "authorization unavailable" in refusals[0][1]


def test_beacon_enqueue_pacer_runs_between_commands(tmp_path, monkeypatch):
    import modules.beacon_loop as beacon_loop

    recorded: list[str] = []
    sleeps: list[float] = []

    def _record(client_id, command, sessions_dir=None):
        recorded.append(command)
        return True

    monkeypatch.setattr(beacon_loop, "queue_beacon_command", _record)
    monkeypatch.setattr(
        beacon_loop,
        "read_records",
        lambda *a, **k: [{"command": "whoami", "output": "ok", "ips": ""}],
    )
    monkeypatch.setattr(beacon_loop, "llm_plan", lambda *a, **k: ["nmap 10.0.0.5", "curl 10.0.0.5", "id"])

    class _Pacer:
        def __init__(self):
            self.calls = 0

        def inter_step_delay(self):
            self.calls += 1
            return 0.25

    pacer = _Pacer()
    config = beacon_loop.BeaconLoopConfig(
        client_id="b1", goal="recon", rounds=1, round_interval_s=0.0, llm_enabled=True
    )
    beacon_loop.run_beacon_loop(
        config,
        log=lambda _line: None,
        sleep=sleeps.append,
        sessions_dir=tmp_path,
        authorize=lambda _command: "",
        pacer=pacer,
    )
    assert len(recorded) == 3
    assert pacer.calls == 2
    assert sleeps.count(0.25) == 2


def test_beacon_round_writes_unified_loop_audit(tmp_path, monkeypatch):
    import modules.beacon_loop as beacon_loop
    import modules.loop_audit as loop_audit

    monkeypatch.setattr(loop_audit, "AUDIT_DIR", tmp_path)
    monkeypatch.setattr(beacon_loop, "queue_beacon_command", lambda *a, **k: True)
    monkeypatch.setattr(
        beacon_loop,
        "read_records",
        lambda *a, **k: [{"command": "whoami", "output": "ok", "ips": ""}],
    )
    monkeypatch.setattr(beacon_loop, "llm_plan", lambda *a, **k: ["id"])
    config = beacon_loop.BeaconLoopConfig(
        client_id="b1",
        goal="recon",
        rounds=1,
        round_interval_s=0.0,
        llm_enabled=True,
        task_id="tbeacon1",
    )
    beacon_loop.run_beacon_loop(
        config,
        log=lambda _line: None,
        sleep=lambda _seconds: None,
        sessions_dir=tmp_path,
        authorize=lambda _command: "",
    )
    rows = [json.loads(line) for line in (tmp_path / "audit_tbeacon1.jsonl").read_text().splitlines()]
    event = next(row for row in rows if row["kind"] == "beacon_round")
    assert event["planned"] == 1
    assert event["queued"] == ["id"]
    assert event["refused"] == []
    assert event["pivot"]["pending"] is False

"""Behaviour tests for the LazyOwn programmatic SDK facade."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sdk import ConfigValidationError, Lazy, ScopeBlocked, SessionPathError


def _write_payload(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "payload.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_config_all_reads_fresh(tmp_path):
    payload = _write_payload(tmp_path, {"rhost": "10.0.0.1"})
    lazy = Lazy(payload_path=payload, sessions_dir=tmp_path / "sessions")
    assert lazy.config.all()["rhost"] == "10.0.0.1"


def test_config_get_default(tmp_path):
    payload = _write_payload(tmp_path, {})
    lazy = Lazy(payload_path=payload, sessions_dir=tmp_path / "sessions")
    assert lazy.config.get("missing", "fallback") == "fallback"


def test_config_set_persists(tmp_path):
    payload = _write_payload(tmp_path, {"rhost": "10.0.0.1"})
    lazy = Lazy(payload_path=payload, sessions_dir=tmp_path / "sessions")
    lazy.config.set("rhost", "10.10.11.5")
    assert json.loads(payload.read_text())["rhost"] == "10.10.11.5"


def test_config_set_rejects_invalid(tmp_path):
    payload = _write_payload(tmp_path, {"rport": "80"})
    lazy = Lazy(payload_path=payload, sessions_dir=tmp_path / "sessions")
    with pytest.raises(ConfigValidationError):
        lazy.config.set("rport", "not-a-port")


def test_sessions_list_and_read(tmp_path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "note.txt").write_text("hello", encoding="utf-8")
    lazy = Lazy(payload_path=_write_payload(tmp_path, {}), sessions_dir=sessions)
    assert "note.txt" in lazy.sessions.list()
    assert lazy.sessions.read("note.txt") == "hello"


def test_sessions_read_nested(tmp_path):
    sessions = tmp_path / "sessions"
    (sessions / "logs").mkdir(parents=True)
    (sessions / "logs" / "beacon.log").write_text("ping", encoding="utf-8")
    lazy = Lazy(payload_path=_write_payload(tmp_path, {}), sessions_dir=sessions)
    assert lazy.sessions.read("logs/beacon.log") == "ping"


def test_sessions_read_missing_is_empty(tmp_path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    lazy = Lazy(payload_path=_write_payload(tmp_path, {}), sessions_dir=sessions)
    assert lazy.sessions.read("ghost.txt") == ""


def test_sessions_path_traversal_blocked(tmp_path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    lazy = Lazy(payload_path=_write_payload(tmp_path, {}), sessions_dir=sessions)
    with pytest.raises(SessionPathError):
        lazy.sessions.read("../payload.json")


def test_sh_runs_through_injected_runner(tmp_path):
    calls = []

    def fake_runner(command, timeout):
        calls.append((command, timeout))
        return "output"

    lazy = Lazy(
        payload_path=_write_payload(tmp_path, {}),
        sessions_dir=tmp_path / "sessions",
        command_runner=fake_runner,
    )
    assert lazy.sh("id") == "output"
    assert calls[0][0] == "id"


def test_scope_check_blocks_offensive_target(tmp_path):
    def enforcing(command, target):
        if target == "1.2.3.4":
            raise ScopeBlocked(target)

    lazy = Lazy(
        payload_path=_write_payload(tmp_path, {}),
        sessions_dir=tmp_path / "sessions",
        scope_check=enforcing,
        command_runner=lambda command, timeout: "",
    )
    with pytest.raises(ScopeBlocked):
        lazy.recon.nmap("1.2.3.4")


def test_scope_dormant_without_check(tmp_path):
    captured = {}

    def fake_runner(command, timeout):
        captured["command"] = command
        return ""

    lazy = Lazy(
        payload_path=_write_payload(tmp_path, {}),
        sessions_dir=tmp_path / "sessions",
        command_runner=fake_runner,
    )
    lazy.recon.ports("10.0.0.1")
    assert "command" not in captured


def test_bof_catalog_filters_and_info(tmp_path):
    lazy = Lazy(payload_path=_write_payload(tmp_path, {}), sessions_dir=tmp_path / "sessions")
    rows = lazy.bof.catalog("whoami", platform="linux")
    assert rows
    assert all(row["platform"] == "linux" for row in rows)
    assert any(row["name"] == "whoami_linux" for row in rows)
    info = lazy.bof.info("whoami_linux")
    assert info["catalog"]["name"] == "whoami_linux"
    assert "error" in lazy.bof.info("ghost_bof")


def test_bof_stage_uses_sessions_dir(tmp_path, monkeypatch):
    import modules.bof_delivery as delivery

    captured = {}

    def fake_stage(name, config=None):
        captured["name"] = name
        captured["sessions_dir"] = config.sessions_dir
        return "/tmp/staged.o"

    monkeypatch.setattr(delivery, "stage_bof", fake_stage)
    lazy = Lazy(payload_path=_write_payload(tmp_path, {}), sessions_dir=tmp_path / "sessions")
    assert lazy.bof.stage("whoami_linux") == "/tmp/staged.o"
    assert captured == {"name": "whoami_linux", "sessions_dir": tmp_path / "sessions"}


def test_bof_run_checks_scope(tmp_path):
    def enforcing(command, target):
        if target == "beacon_out":
            raise ScopeBlocked(target)

    lazy = Lazy(
        payload_path=_write_payload(tmp_path, {}),
        sessions_dir=tmp_path / "sessions",
        scope_check=enforcing,
    )
    with pytest.raises(ScopeBlocked):
        lazy.bof.run("whoami_linux", "beacon_out")


def test_bof_run_and_results_delegate(tmp_path, monkeypatch):
    import modules.bof_delivery as delivery

    captured = {}

    def fake_run(name, client_id, args=None, *, wait=0.0, config=None, payload=None):
        captured["run"] = (name, client_id, args, wait, config.sessions_dir)
        return {"delivered": True}

    def fake_results(client_id, limit=20, config=None):
        captured["results"] = (client_id, limit, config.sessions_dir)
        return [{"command": "bof:x"}]

    monkeypatch.setattr(delivery, "run_bof", fake_run)
    monkeypatch.setattr(delivery, "bof_results", fake_results)
    lazy = Lazy(payload_path=_write_payload(tmp_path, {}), sessions_dir=tmp_path / "sessions")
    outcome = lazy.bof.run("whoami_linux", "beacon_1", args=["-a"], wait=5)
    rows = lazy.bof.results("beacon_1", limit=3)
    assert outcome == {"delivered": True}
    assert rows == [{"command": "bof:x"}]
    assert captured["run"] == ("whoami_linux", "beacon_1", ["-a"], 5, tmp_path / "sessions")
    assert captured["results"] == ("beacon_1", 3, tmp_path / "sessions")


def test_sh_blocks_target_native_windows_command_on_operator_host(tmp_path, monkeypatch):
    from modules import lazy_osinfer
    from sdk import HostCommandBlocked

    calls = []

    def fake_runner(command, timeout):
        calls.append(command)
        return "operator output"

    payload = _write_payload(tmp_path, {"rhost": "192.168.122.127"})
    sessions = tmp_path / "sessions"
    sessions.mkdir(exist_ok=True)
    lazy = Lazy(payload_path=payload, sessions_dir=sessions, command_runner=fake_runner)
    monkeypatch.setattr(lazy_osinfer, "host_os_for_target", lambda _target: "windows")
    with pytest.raises(HostCommandBlocked) as excinfo:
        lazy.sh("tasklist /svc")
    assert "operator host" in str(excinfo.value)
    assert calls == []
    assert lazy.sh("nmap -sV 192.168.122.127") == "operator output"

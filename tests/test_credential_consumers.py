"""SSH/auto_pwn, handoff fallback and SDK all consume one credential source."""

from __future__ import annotations

import json

import pytest


def _sessions(tmp_path, credentials):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "world_model.json").write_text(
        json.dumps(
            {"hosts": {"10.0.0.5": {"services": {"22": {"port": 22, "name": "ssh"}}}}, "credentials": credentials}
        ),
        encoding="utf-8",
    )
    return sessions


def test_session_manager_resolves_host_bound_world_credentials(tmp_path, monkeypatch):
    import modules.atomic_exploit.session_manager as sm
    import modules.autonomous_exploit_engine as aee

    sessions = _sessions(
        tmp_path,
        [
            {"value": "sshuser:HostSecret1!", "host": "10.0.0.5", "service": "ssh", "confirmed": True},
            {"value": "other:OtherSecret1!", "host": "10.0.0.6"},
        ],
    )
    monkeypatch.setattr(aee, "SESSIONS_DIR", sessions)
    monkeypatch.setattr("core.config.load_payload", lambda *a, **k: {})
    assert sm._payload_credentials("10.0.0.5") == ("sshuser", "HostSecret1!")
    assert sm._payload_credentials("10.0.0.6") == ("other", "OtherSecret1!")
    assert sm._payload_credentials("10.0.0.7") == ("", "")


def test_atomic_builder_renders_world_credentials_for_target(tmp_path, monkeypatch):
    import modules.atomic_exploit.executor as executor
    from modules.atomic_exploit.parser import ExploitCommand, ExploitSpec
    from modules.atomic_exploit_bridge import build_commands

    sessions = _sessions(tmp_path, [{"value": "svc:BuilderPass1!", "host": "10.0.0.5", "service": "ssh"}])
    monkeypatch.setattr(executor, "_SESSIONS_DIR", sessions)
    monkeypatch.setattr("core.config.load_payload", lambda *a, **k: {})
    spec = ExploitSpec(
        id="cred",
        mitre_id="T1078",
        commands=[ExploitCommand(run="tool -u {ruserlogin} -p {rpassword}", timeout=10)],
    )
    rendered = build_commands(spec, rhost="10.0.0.5")[0][0]
    assert "svc" in rendered and "BuilderPass1!" in rendered


def test_handoff_resolves_world_model_credentials(tmp_path, monkeypatch):
    from modules import lazy_handoff

    sessions = _sessions(
        tmp_path,
        [{"value": "Administrator:WinRmPass1!", "host": "10.0.0.5", "service": "winrm", "confirmed": True}],
    )
    monkeypatch.setattr("core.config.load_payload", lambda *a, **k: {})
    assert lazy_handoff._handoff_credentials({}, "10.0.0.5", sessions) == ("Administrator", "WinRmPass1!")
    assert lazy_handoff._handoff_credentials({}, "10.0.0.6", sessions) == ("", "")


def test_sdk_creds_for_host_is_host_bound_and_scope_checked(tmp_path):
    from sdk import Lazy, ScopeBlocked

    sessions = _sessions(
        tmp_path,
        [
            {"value": "svc:SdkSecret1!", "host": "10.0.0.5", "confirmed": True},
            {"value": "other:OtherSecret1!", "host": "10.0.0.6"},
        ],
    )
    payload = tmp_path / "payload.json"
    payload.write_text(json.dumps({"start_user": "op", "start_pass": "PayloadPass1!"}), encoding="utf-8")
    lazy = Lazy(payload_path=payload, sessions_dir=sessions)
    rows = lazy.creds.for_host("10.0.0.5")
    users = {row["username"] for row in rows}
    assert users == {"op", "svc"}
    assert all(row["host"] == "10.0.0.5" for row in rows)
    assert "OtherSecret1!" not in {row["password"] for row in rows}

    def enforce(command, target):
        if target == "10.0.0.6":
            raise ScopeBlocked(target)

    lazy2 = Lazy(payload_path=payload, sessions_dir=sessions, scope_check=enforce)
    with pytest.raises(ScopeBlocked):
        lazy2.creds.for_host("10.0.0.6")


def test_probe_foothold_verifies_cached_session_without_reopening(monkeypatch):
    from modules.atomic_exploit import repl

    calls = []

    def probe(target, command="id -u"):
        calls.append(command)
        if command == "id":
            return {"output": "uid=0(root) gid=0(root) groups=0(root)", "owner": "vsftpd_backdoor"}
        return None

    monkeypatch.setattr(repl, "_winbox_agent_session", lambda target: None)
    monkeypatch.setattr(repl, "probe_live_shell", probe)
    result = repl.probe_foothold("10.0.0.5")
    assert result["live"] is True
    assert result["via"] == "vsftpd_backdoor"
    assert "uid=0(root)" in result["output"]
    assert calls == ["id"]

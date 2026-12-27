"""Credential validation probes and auto_populate trust boundary."""

from __future__ import annotations

import argparse
import stat
from pathlib import Path
from types import SimpleNamespace

from modules import credential_probe


def test_normalize_services_maps_ports_and_names_priority():
    services = [
        {"port": 5985, "name": "http"},
        {"port": 445, "name": "microsoft-ds"},
        {"port": 22, "name": "ssh"},
        {"port": 9999, "name": "unknown"},
    ]
    assert credential_probe.normalize_services(services) == [
        ("ssh", 22),
        ("smb", 445),
        ("winrm", 5985),
    ]


def test_validate_credentials_stops_on_first_accept(monkeypatch):
    monkeypatch.setattr(
        credential_probe,
        "_probe_config",
        lambda: {"enabled": True, "window_sec": 900.0, "max_attempts_per_account": 2, "lockout_threshold": 0, "strict_host_key": True},
    )
    calls = []

    def fake_ssh(target, user, secret, port, timeout):
        calls.append(("ssh", target, user, port))
        return False, "ssh authentication rejected"

    def fake_smb(target, user, secret, port, timeout):
        calls.append(("smb", target, user, port))
        return True, "smb login accepted"

    monkeypatch.setitem(credential_probe._PROBES, "ssh", fake_ssh)
    monkeypatch.setitem(credential_probe._PROBES, "smb", fake_smb)
    rows = credential_probe.validate_credentials(
        "10.0.0.5",
        [("alice", "Secret1!")],
        [{"port": 445, "name": "smb"}, {"port": 22, "name": "ssh"}],
    )
    assert len(rows) == 1
    assert rows[0].ok is True
    assert rows[0].service == "smb"
    assert rows[0].port == 445
    assert "Secret1!" not in repr(rows[0])
    assert calls == [("ssh", "10.0.0.5", "alice", 22), ("smb", "10.0.0.5", "alice", 445)]


def test_validate_credentials_without_services_returns_rejected():
    rows = credential_probe.validate_credentials("10.0.0.5", [("a", "b")], [])
    assert rows and rows[0].ok is False
    assert "no supported open service" in rows[0].detail


def test_ssh_probe_uses_sshpass_env_not_password_argv(monkeypatch):
    monkeypatch.setattr(credential_probe.shutil, "which", lambda name: f"/usr/bin/{name}")
    captured = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = list(argv)
        captured["env"] = kwargs.get("extra_env")
        return SimpleNamespace(returncode=0, stdout=f"{credential_probe._OK_MARKER}\n", stderr="")

    monkeypatch.setattr("core.safe_exec.safe_run_argv", fake_run)
    ok, _detail = credential_probe._probe_ssh("10.0.0.5", "alice", "Secret1!", 22, 3.0)
    assert ok is True
    assert "Secret1!" not in " ".join(captured["argv"])
    assert captured["env"] == {"SSHPASS": "Secret1!"}
    assert "sshpass" in captured["argv"] and "-e" in captured["argv"]


def test_smb_probe_reads_owner_only_auth_file_and_cleans_up(monkeypatch):
    monkeypatch.setattr(credential_probe.shutil, "which", lambda name: f"/usr/bin/{name}")
    seen = {}

    def fake_run(argv, **kwargs):
        assert "Secret1!" not in " ".join(argv)
        path = Path(argv[argv.index("-A") + 1])
        seen["mode"] = stat.S_IMODE(path.stat().st_mode)
        seen["content"] = path.read_text(encoding="utf-8")
        seen["path"] = path
        return SimpleNamespace(returncode=0, stdout="Server time", stderr="")

    monkeypatch.setattr("core.safe_exec.safe_run_argv", fake_run)
    ok, _detail = credential_probe._probe_smb("10.0.0.5", "alice", "Secret1!", 445, 3.0)
    assert ok is True
    assert seen["mode"] == 0o600
    assert "password = Secret1!" in seen["content"]
    assert not seen["path"].exists()


def _write_scan(path: Path, target: str) -> None:
    path.write_text(
        f'''<?xml version="1.0"?>
<nmaprun>
  <host>
    <address addr="{target}" addrtype="ipv4"/>
    <ports>
      <port protocol="tcp" portid="22"><state state="open"/><service name="ssh"/></port>
      <port protocol="tcp" portid="445"><state state="open"/><service name="microsoft-ds"/></port>
    </ports>
  </host>
</nmaprun>
''',
        encoding="utf-8",
    )


def _auto_populate(tmp_path, monkeypatch, verdicts):
    from cli.commands import mcp_bridge

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    target = "192.168.122.127"
    _write_scan(sessions / f"scan_{target}.nmap.xml", target)
    creds = sessions / "credentials.txt"
    creds.write_text("Administrator:WinboxP@ss123\n", encoding="utf-8")
    monkeypatch.setattr(mcp_bridge, "SESSIONS_DIR", str(sessions))

    from modules import execution_integrity

    def fake_provenance(path, sessions_dir=None):
        return {"ok": True} if str(path).endswith(".nmap.xml") else None

    monkeypatch.setattr(execution_integrity, "artifact_provenance", fake_provenance)
    captured = []
    monkeypatch.setattr(
        credential_probe,
        "validate_credentials",
        lambda target, pairs, services, **kwargs: captured.append((list(pairs), list(services))) or verdicts,
    )
    monkeypatch.setattr("modules.intelligence_engine.get_intelligence_engine", lambda: SimpleNamespace(run_full_cycle=lambda target: {"facts_ingested": 0, "assessments_count": 0}))
    world = SimpleNamespace(consume_policy_facts=lambda **kw: 0, add_credential=lambda *a, **k: None, link_credential_to_success=lambda *a, **k: None)
    monkeypatch.setattr("modules.world_model.get_world_model", lambda: world)
    saved = []
    monkeypatch.setattr(mcp_bridge, "save_payload", lambda data: saved.append(dict(data)))
    cmds = SimpleNamespace(
        params={"rhost": target, "lhost": "192.168.122.1"},
        _refresh_aliases=lambda: None,
    )
    underlying = getattr(mcp_bridge.McpBridgeCommandSet.do_auto_populate, "__wrapped__")
    underlying(cmds, argparse.Namespace(target=target, target_flag="", force=False))
    return captured, saved


def test_auto_populate_tests_unverified_credentials_and_uses_validated(tmp_path, monkeypatch):
    verdicts = [credential_probe.CredentialValidation("Administrator", "WinboxP@ss123", True, "ssh", 22, "ssh login accepted")]
    captured, saved = _auto_populate(tmp_path, monkeypatch, verdicts)
    assert captured and captured[0][0] == [("Administrator", "WinboxP@ss123")]
    ports = {row["port"] for row in captured[0][1]}
    assert ports == {22, 445}
    assert saved and saved[0]["start_user"] == "Administrator"
    assert saved[0]["start_pass"] == "WinboxP@ss123"


def test_auto_populate_keeps_unverified_rejected_credentials_out(tmp_path, monkeypatch):
    verdicts = [credential_probe.CredentialValidation("Administrator", "WinboxP@ss123", False, detail="ssh: rejected")]
    captured, saved = _auto_populate(tmp_path, monkeypatch, verdicts)
    assert captured
    assert saved == []

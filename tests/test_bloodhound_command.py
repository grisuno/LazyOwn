"""Canonical BloodHound command builder and raw-command repair."""

from __future__ import annotations

import json
import shlex

from modules import bloodhound_command


def _payload() -> dict:
    return {
        "rhost": "192.168.122.127",
        "domain": "redlab.local",
        "subdomain": "dc01",
        "start_user": "Administrator",
        "start_pass": "WinboxP@ss123",
    }


def test_build_command_uses_payload_context_and_quotes_secrets():
    cmd = bloodhound_command.build_command("192.168.122.127", payload=_payload())
    tokens = shlex.split(cmd)
    assert tokens[0] == "bloodhound-python"
    assert tokens[tokens.index("-u") + 1] == "Administrator"
    assert tokens[tokens.index("-p") + 1] == "WinboxP@ss123"
    assert tokens[tokens.index("-d") + 1] == "redlab.local"
    assert tokens[tokens.index("-gc") + 1] == "dc01.redlab.local"
    assert tokens[tokens.index("-ns") + 1] == "192.168.122.127"
    assert tokens[tokens.index("-c") + 1] == "all"
    assert "--zip" in tokens


def test_repair_replaces_broken_raw_command_with_canonical():
    raw = (
        "cd sessions && bloodhound-python -u Administrator -p $(cat /tmp/.pass 2>/dev/null || echo \"\") "
        "-ns 192.168.122.127 -gc -d target.corp.local --zip 2>&1 || echo BLOODHOUND_NOT_FOUND"
    )
    cmd, reason = bloodhound_command.repair_command(raw, payload=_payload())
    assert "replaced" in reason
    assert "$(cat" not in cmd
    assert "BLOODHOUND_NOT_FOUND" not in cmd
    assert "target.corp.local" not in cmd
    assert "WinboxP@ss123" in cmd
    assert "redlab.local" in cmd
    assert "dc01.redlab.local" in cmd
    assert "--zip" in cmd
    assert "-c all" in cmd


def test_repair_leaves_cli_bloodhound_verb_untouched():
    cmd, reason = bloodhound_command.repair_command("bloodhound 10.0.0.5", payload=_payload())
    assert cmd == "bloodhound 10.0.0.5"
    assert reason == ""


def test_sdk_sh_repairs_raw_bloodhound_command(tmp_path):
    from sdk import Lazy

    payload = tmp_path / "payload.json"
    payload.write_text(json.dumps(_payload()), encoding="utf-8")
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    seen = []

    def fake_runner(command, timeout):
        seen.append(command)
        return "collected"

    lazy = Lazy(payload_path=payload, sessions_dir=sessions, command_runner=fake_runner)
    raw = "bloodhound-python -u Administrator -p '' -ns 192.168.122.127 -d wrong.local --zip"
    assert lazy.sh(raw) == "collected"
    assert len(seen) == 1
    assert "WinboxP@ss123" in seen[0]
    assert "redlab.local" in seen[0]
    assert "wrong.local" not in seen[0]


def test_recon_bloodhound_builds_and_ingests(tmp_path, monkeypatch):
    from sdk import Lazy

    payload = tmp_path / "payload.json"
    payload.write_text(json.dumps(_payload()), encoding="utf-8")
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    seen = []
    targets = []

    def fake_runner(command, timeout):
        seen.append(command)
        return "collector output"

    def fake_scope(command, target):
        targets.append((command, target))

    monkeypatch.setattr("sdk.facade.is_binary_present", lambda name: True)
    lazy = Lazy(
        payload_path=payload,
        sessions_dir=sessions,
        command_runner=fake_runner,
        scope_check=fake_scope,
    )
    out = lazy.recon.bloodhound("192.168.122.127", timeout=5.0)
    assert "collector output" in out
    assert seen and "bloodhound-python" in seen[0] and "WinboxP@ss123" in seen[0]
    assert targets and targets[0][1] == "192.168.122.127"

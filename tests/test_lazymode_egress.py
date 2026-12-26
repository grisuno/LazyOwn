"""Kernel-enforced egress sandbox, broker and fail-closed contracts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import core.egress_sandbox as sandbox
from sdk.errors import ScopeBlocked
from sdk.lazymode import run_python
from sdk.lazymode.runner import build_scope_check


def _payload(tmp_path: Path, data: dict | None = None) -> tuple[Path, Path]:
    path = tmp_path / "payload.json"
    path.write_text(json.dumps(data or {"rhost": "10.0.0.5"}), encoding="utf-8")
    sessions = tmp_path / "sessions"
    sessions.mkdir(exist_ok=True)
    return path, sessions


def _isolation_available(monkeypatch, mode: str) -> bool:
    monkeypatch.setenv(sandbox.ISOLATION_ENV, mode)
    sandbox.reset_probe_cache()
    return sandbox.detect_isolation().get("mode") == mode


def test_scope_check_closes_no_target_fail_open(tmp_path):
    payload = {"scope": ["10.0.0.0/24"], "scope_enforcement": "enforce", "lhost": "127.0.0.1"}
    check = build_scope_check(payload)
    with pytest.raises(ScopeBlocked):
        check("nmap -sV", "")
    with pytest.raises(ScopeBlocked):
        check("curl http://8.8.8.8/", "")
    assert check("id", "") is None
    assert check("curl http://10.0.0.5/", "") is None
    with pytest.raises(ScopeBlocked):
        check("nmap", "8.8.8.8")


def test_fail_closed_when_no_isolation_available(tmp_path, monkeypatch):
    payload, sessions = _payload(tmp_path)
    monkeypatch.setenv(sandbox.ISOLATION_ENV, "none")
    outcome = run_python("result = 1", payload_path=payload, sessions_dir=sessions)
    assert outcome.ok is False
    assert "egress sandbox unavailable" in outcome.error
    assert "fail-closed" in outcome.error


def test_manual_off_policy_allows_direct_socket(tmp_path, monkeypatch):
    payload, sessions = _payload(tmp_path, {"rhost": "10.0.0.5", "egress_policy": "off"})
    script = (
        "import socket\n"
        "s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
        "s.close()\n"
        "result = {'created': True}\n"
    )
    outcome = run_python(script, payload_path=payload, sessions_dir=sessions)
    assert outcome.ok is True and outcome.result == {"created": True}


def test_netns_blocks_direct_network_and_broker_runs_command(tmp_path, monkeypatch):
    if not _isolation_available(monkeypatch, "netns"):
        pytest.skip("network namespaces unavailable in this environment")
    payload, sessions = _payload(tmp_path)
    script = (
        "import socket\n"
        "blocked = False\n"
        "err = ''\n"
        "try:\n"
        "    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
        "    s.settimeout(0.5)\n"
        "    s.connect(('1.1.1.1', 80))\n"
        "except OSError as exc:\n"
        "    blocked = True\n"
        "    err = type(exc).__name__\n"
        "out = lazy.sh('echo broker-ok')\n"
        "result = {'blocked': blocked, 'err': err, 'out': out}\n"
    )
    outcome = run_python(script, payload_path=payload, sessions_dir=sessions, egress_policy="enforce")
    assert outcome.ok is True, outcome.error
    assert outcome.result["blocked"] is True
    assert "broker-ok" in outcome.result["out"]


def test_seccomp_blocks_socket_creation_and_broker_sh_works(tmp_path, monkeypatch):
    if not _isolation_available(monkeypatch, "seccomp"):
        pytest.skip("seccomp filter unavailable in this environment")
    payload, sessions = _payload(tmp_path)
    script = (
        "import socket\n"
        "blocked = False\n"
        "try:\n"
        "    socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
        "except OSError:\n"
        "    blocked = True\n"
        "out = lazy.sh('echo seccomp-broker-ok')\n"
        "result = {'blocked': blocked, 'out': out}\n"
    )
    outcome = run_python(script, payload_path=payload, sessions_dir=sessions, egress_policy="enforce")
    assert outcome.ok is True, outcome.error
    assert outcome.result["blocked"] is True
    assert "seccomp-broker-ok" in outcome.result["out"]


def test_broker_enforces_scope_for_child_commands(tmp_path, monkeypatch):
    if not _isolation_available(monkeypatch, "seccomp"):
        pytest.skip("seccomp filter unavailable in this environment")
    payload, sessions = _payload(
        tmp_path,
        {"rhost": "10.0.0.5", "scope": ["10.0.0.0/24"], "scope_enforcement": "enforce"},
    )
    script = (
        "blocked = False\n"
        "try:\n"
        "    lazy.sh('curl http://8.8.8.8/')\n"
        "except Exception:\n"
        "    blocked = True\n"
        "result = {'blocked': blocked}\n"
    )
    outcome = run_python(script, payload_path=payload, sessions_dir=sessions, egress_policy="enforce")
    assert outcome.ok is True, outcome.error
    assert outcome.result == {"blocked": True}


def test_scope_check_blocks_opaque_wrappers_and_quoted_network_without_target():
    payload = {"scope": ["10.0.0.0/24"], "scope_enforcement": "enforce", "lhost": "127.0.0.1"}
    check = build_scope_check(payload)
    with pytest.raises(ScopeBlocked):
        check("bash -c 'echo hello'", "")
    with pytest.raises(ScopeBlocked):
        check("python3 -c 'print(1)'", "")
    with pytest.raises(ScopeBlocked):
        check("sh -c 'curl $TARGET'", "")
    with pytest.raises(ScopeBlocked):
        check("echo hi | bash", "")
    assert check("echo hello", "") is None
    assert check("id", "") is None
    warn = build_scope_check({"scope": ["10.0.0.0/24"], "scope_enforcement": "warn"})
    assert warn("bash -c 'echo hello'", "") is None

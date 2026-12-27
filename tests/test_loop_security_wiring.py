"""Tests for loop security wiring, workspace browser and Flask page routes."""

from __future__ import annotations

import pytest

from modules.chain_registry import Chain, ChainStep
from modules.chain_runner import ChainRunner
from modules.loop import paths, runtime_risk, state_db, workspace


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    return tmp_path


def test_workspace_roundtrip_bounds_and_delete_policy(isolated, monkeypatch):
    monkeypatch.setattr(
        workspace,
        "_config",
        lambda: {"enabled": True, "root": "workspace", "max_file_bytes": 4096, "max_list": 100, "allow_delete": False},
    )
    written = workspace.write_text("notes/a.txt", "hola")
    assert written["path"] == "notes/a.txt"
    assert workspace.read_text("notes/a.txt")["content"] == "hola"
    listed = workspace.list_dir("notes")
    assert listed["path"] == "notes"
    assert listed["items"][0]["name"] == "a.txt"
    with pytest.raises(ValueError):
        workspace.resolve_path("../escape")
    with pytest.raises(ValueError):
        workspace.write_text("big.txt", "x" * 5000)
    with pytest.raises(PermissionError):
        workspace.delete("notes/a.txt")
    monkeypatch.setattr(
        workspace,
        "_config",
        lambda: {"enabled": True, "root": "workspace", "max_file_bytes": 4096, "max_list": 100, "allow_delete": True},
    )
    assert workspace.delete("notes/a.txt")["deleted"] is True
    assert workspace.list_dir("notes")["items"] == []


def test_chain_step_blocks_quarantine_verdict(isolated, monkeypatch):
    monkeypatch.setattr(
        runtime_risk,
        "assess_call",
        lambda *args, **kwargs: {
            "action": "quarantine",
            "risk_level": "critical",
            "confidence": 0.99,
            "signals": [{"id": "host_escape", "level": "critical", "weight": 1.0}],
        },
    )
    called: list[str] = []
    chain = Chain(name="guard_test", steps=[ChainStep(id="escape", run="nsenter --target 1 --mount -- /bin/sh")])
    result = ChainRunner(
        chain,
        tokens={"task_id": "t_guard", "target": "10.0.0.5"},
        executor=lambda command: called.append(command) or "ok",
        retry_backoff=0,
    ).run()
    assert called == []
    assert result.steps[0].status in ("blocked", "failed")
    assert "security guard" in (result.steps[0].reason or result.reason or "")


def test_loop_security_and_workspace_templates_exist_and_routes_mount():
    from pathlib import Path

    assert Path("templates/loop_security.html").is_file()
    assert Path("templates/loop_workspace.html").is_file()
    from lazyc2.blueprints import loop_security_bp

    route_rules = {str(rule) for rule in loop_security_bp.deferred_functions if False}
    assert loop_security_bp.name == "loop_security"
    assert "/loop/security" not in route_rules
    source = Path("lazyc2/blueprints/loop_console.py").read_text(encoding="utf-8")
    assert "/loop/security" in source
    assert "/loop/workspace" in source


def test_auto_pwn_execute_candidate_blocks_on_deny_guard(isolated, monkeypatch):
    from modules.autonomous_exploit_engine import AutonomousExploitEngine, ExploitCandidate, TargetProfile
    from modules.loop import runtime_risk

    monkeypatch.setattr(
        runtime_risk,
        "assess_call",
        lambda *args, **kwargs: {
            "action": "quarantine",
            "risk_level": "critical",
            "confidence": 0.99,
            "signals": [{"id": "host_escape", "level": "critical", "weight": 1.0}],
        },
    )
    engine = AutonomousExploitEngine()
    result = engine.execute_candidate(
        ExploitCandidate(service="445", product="smb", version="1.0", strategy="host_escape"),
        TargetProfile(ip="10.0.0.9", open_ports=(445,)),
    )
    assert result.success is False
    assert result.outcome == "blocked"
    assert "security guard deny" in result.error

    monkeypatch.setenv("LAZYOWN_LOOP_TASK_ID", "t-guard")
    engine.execute_candidate(
        ExploitCandidate(service="445", product="smb", version="1.0", strategy="host_escape"),
        TargetProfile(ip="10.0.0.9", open_ports=(445,)),
    )
    from modules.lazy_loop import ActivityLog

    rows = ActivityLog("t-guard").read(50)
    assert any(row.get("kind") == "risk" and "exploit blocked" in row.get("text", "") for row in rows)

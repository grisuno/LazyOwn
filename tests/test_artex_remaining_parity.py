"""Remaining ARTEX-Ultra parity: runtime policy, audit, intel, evolution, GUI wiring."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

import modules.loop_audit as loop_audit
from modules import notification_hub
from modules.loop import (
    anti_trap,
    detection_validation,
    egress_guard,
    paths,
    runtime_risk,
    security_evolution,
    state_db,
    threat_intel_hub,
)


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("LAZYOWN_LOOP_DB", str(tmp_path / "loop.db"))
    state_db.reset_schema_cache()
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    yield tmp_path
    state_db.reset_schema_cache()


def test_runtime_policy_persists_and_read_only_blocks(isolated):
    assert runtime_risk.policy()["read_only_mode"] is False
    policy = runtime_risk.set_policy({"read_only_mode": True, "mode": "enforce"}, "admin", "lockdown")
    assert policy["read_only_mode"] is True
    verdict = runtime_risk.assess_call("Bash", "touch /tmp/newfile", mode_override="enforce")
    assert verdict["action"] in ("pause", "quarantine")
    assert "read_only_mode" in {signal["id"] for signal in verdict["signals"]}
    assert any(row["policy"] == "runtime_policy" for row in runtime_risk.decisions(limit=20))
    runtime_risk.set_policy({"read_only_mode": False}, "admin", "resume")
    assert runtime_risk.policy()["read_only_mode"] is False


def test_taint_expires_and_is_listed(isolated):
    runtime_risk.taint_task("texpire", "untrusted", "test")
    assert runtime_risk.is_task_tainted("texpire") is True
    assert any(row["task_id"] == "texpire" for row in runtime_risk.tainted_tasks())
    conn = state_db.connect()
    conn.execute("UPDATE tainted_tasks SET expires_at = ? WHERE task_id = ?", (time.time() - 5, "texpire"))
    conn.commit()
    conn.close()
    assert runtime_risk.is_task_tainted("texpire") is False


def test_egress_policy_and_guard_blocks_non_proxy_tools(isolated, monkeypatch):
    monkeypatch.setattr("modules.lazy_loop._store_path", lambda name: isolated / name)
    egress_guard.set_config({"mode": "enforce", "allowlist": ["example.com"], "ports": [443]}, "admin", "test")
    try:
        assert egress_guard.enforcing() is True
        assert egress_guard.allows_all() is False
        assert egress_guard.uses_non_proxy_egress("ssh root@evil.test")
        assert not egress_guard.uses_non_proxy_egress("curl https://example.com")
        from modules.loop.guard import Guard

        guard = Guard("egress-task")
        denied = guard.check("web_search", "search the web")
        assert denied["action"] == "deny" and denied["source"] == "egress_guard"
        denied_shell = guard.check("Bash", "ssh root@evil.test")
        assert denied_shell["action"] == "deny" and denied_shell["source"] == "egress_guard"
    finally:
        egress_guard.set_config({"mode": "monitor", "allowlist": ["*"], "ports": []}, "admin", "reset")


def test_guard_runs_risk_even_when_allow_rule_matches(isolated, monkeypatch):
    monkeypatch.setattr("modules.lazy_loop._store_path", lambda name: isolated / name)
    from modules.loop.guard import Guard

    guard = Guard("risk-rule-task")
    guard.add_rule("credentials", "allow", "allowed by operator", priority=100)
    decision = guard.check("Bash", "cat ~/.aws/credentials")
    assert decision["action"] != "allow"
    assert decision.get("risk")


def test_anti_trap_command_supply_chain_signal(isolated):
    signals = anti_trap.command_signals("git clone http://repo.example/pkg@main")
    assert any(signal["id"] == "supply_chain_mutable" for signal in signals)


def test_audit_events_health_and_trim_rechains(isolated, monkeypatch):
    monkeypatch.setattr(loop_audit, "AUDIT_MAX_RECORDS", 4)
    monkeypatch.setattr(loop_audit, "AUDIT_DIR", isolated)
    path = isolated / "audit_trim.jsonl"
    audit = loop_audit.LoopAudit("trim", path=path)
    for index in range(6):
        audit.record("command", command=f"echo {index}")
    report = audit.verify_chain_report()
    assert report["ok"] is True and report["rows"] == 4
    assert loop_audit.events("trim", limit=10)
    health = loop_audit.health()
    assert health["enabled"] is True and health["broken"] == 0


def test_intel_lifecycle_feed_toggle_quarantine_and_size_cap(isolated):
    feed = threat_intel_hub.register_feed("lab", "https://feed.example", "MIT", "untrusted")
    sigma = "title: Suspicious\ndetection:\n  selection:\n    command: 'bad'\n  condition: selection\n"
    imported = threat_intel_hub.import_content(feed["id"], sigma, fmt="sigma")
    rule_id = imported["rules"][0]["rule_id"]
    assert threat_intel_hub.transition_rule(rule_id, "validated", "admin", "ok")["status"] == "validated"
    assert threat_intel_hub.transition_rule(rule_id, "approved", "admin", "ok")["status"] == "approved"
    assert threat_intel_hub.transition_rule(rule_id, "active", "admin", "ok")["status"] == "active"
    assert len(threat_intel_hub.rule_versions(rule_id)) == 1
    with pytest.raises(ValueError):
        threat_intel_hub.transition_rule(rule_id, "validated", "admin", "bad")
    disabled = threat_intel_hub.set_feed_active(feed["id"], False, "admin", "paused")
    assert disabled["active"] == 0
    bad = threat_intel_hub.import_content(feed["id"], "title: [broken", fmt="sigma")
    qid = threat_intel_hub.quarantine_rows()[0]["id"]
    assert bad["quarantined"] >= 1
    assert threat_intel_hub.resolve_quarantine(qid, False, "admin", "reject")["status"] == "rejected"
    with pytest.raises(ValueError):
        threat_intel_hub.import_content(feed["id"], "x" * (threat_intel_hub.MAX_SIGMA_BYTES + 1), fmt="sigma")


def test_validation_findings_and_release_package_nodes(isolated):
    now = time.time()
    plan = detection_validation.create_plan("alice", "validation", now - 10, now + 3600, ["10.0.0.5"], ["stop"], detector="sigma")
    detection_validation.submit_plan(plan["id"])
    detection_validation.approve_plan(plan["id"], "admin", "ok")
    run = detection_validation.start_run(plan["id"], "alice")
    csv_text = "expected,detected,attack,evidence\nmalicious,false,TA0001,no\nbenign,true,,yes\n"
    detection_validation.import_results(plan["id"], csv_text, "csv", run_id=run["id"])
    metrics = detection_validation.compute_metrics(plan["id"])
    assert len(metrics["missed_cases"]) == 1 and len(metrics["false_positive_cases"]) == 1
    assert detection_validation.report(plan["id"])["metrics"]["missed"] == 1
    findings = security_evolution.findings_from_validation(run["id"])
    assert len(findings) == 2
    proposal = security_evolution.create_proposal(
        "alice", "fix", [findings[0]["id"]], "rerun", "rollback", {"rules": {"r1": "body"}}
    )
    security_evolution.submit_proposal(proposal["id"])
    security_evolution.approve_proposal(proposal["id"], "admin", "ok")
    released = security_evolution.create_release(proposal["id"], "1.0", "admin", {"rules": {"r1": "body"}})
    package = security_evolution.release_package("1.0")
    assert package["hash"] == released["hash"] and "policy_snapshot" in package["payload"]
    assert security_evolution.release_key_status()["current_public_key"]
    rejected = security_evolution.reject_proposal(
        security_evolution.create_proposal("alice", "second", [findings[1]["id"]], "rerun", "rollback", {})["id"],
        "admin",
        "no",
    )
    assert rejected["status"] == "rejected"


def test_notification_retry_and_delivery_filters(isolated, monkeypatch):
    monkeypatch.setenv("LAZY_NOTIFY_ALLOW_LOCAL", "1")
    monkeypatch.setattr(notification_hub, "_validate_config", lambda kind, cfg: None)
    monkeypatch.setattr(paths, "store_dir_override", paths.store_dir_override)
    monkeypatch.setattr("modules.loop.paths.STORE_DIR", isolated)
    monkeypatch.setattr("modules.loop.paths.store_path", lambda name: isolated / name)
    from modules.loop import state_db as store_db

    monkeypatch.setattr(store_db, "default_db_path", lambda: isolated / "notify.db")
    store_db.reset_schema_cache()
    attempts = {"n": 0}

    def deliver(channel, title, text):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("temporary failure")
        return "ok"

    monkeypatch.setattr(notification_hub, "_deliver", deliver)
    channel = notification_hub.create_channel("ops", "webhook", {"url": "https://hooks.example/a"})
    rows = notification_hub.dispatch_event("finding_created", "subject", "body", severity="high")
    assert rows[0]["state"] == "failed"
    retried = notification_hub.retry_delivery(rows[0]["id"])
    assert retried["state"] == "sent" and retried["attempts"] == 2
    assert notification_hub.deliveries(limit=10, channel_id=channel["id"], event_kind="finding_created")
    store_db.reset_schema_cache()


def test_chat_conversations_pin_rename_and_mentions(isolated, monkeypatch):
    from modules.lazy_loop import TaskChat

    monkeypatch.setattr("modules.lazy_loop._store_path", lambda name: isolated / name)
    chat = TaskChat()
    chat.say("t1", "hello", session="alpha")
    chat.say("t1", "second", session="beta")
    pinned = chat.update_conversation("t1", "alpha", pinned=True)
    assert pinned["pinned"] is True
    renamed = chat.update_conversation("t1", "alpha", title="Primary")
    assert renamed["title"] == "Primary"
    rows = chat.conversations("t1")
    assert rows[0]["session"] == "alpha" and rows[0]["pinned"] is True
    from modules import lazy_mentions

    assert lazy_mentions.compose_message("no mentions") == "no mentions"
    assert lazy_mentions.parse_mentions("see @[asset#1] and @[finding#2]") == [
        {"kind": "asset", "id": 1},
        {"kind": "finding", "id": 2},
    ]


def test_gui_nav_templates_and_lazyaddon_parity():
    nav = Path("templates/_loop_nav.html").read_text(encoding="utf-8")
    assert "loop_notify_page" in nav and "loop_approvals_page" in nav
    assert Path("templates/loop_approvals.html").is_file()
    for needle in ["lz-pol-save", "lz-eg-save", "lz-audit-verify-btn", "lz-evolution-findings", "data-q-action"]:
        assert needle in Path("templates/loop_security.html").read_text(encoding="utf-8")
    notify = Path("templates/loop_notify.html").read_text(encoding="utf-8")
    assert "data-del-retry" in notify and "lz-nc-rate" in notify
    assert "lz-raw-records" in Path("templates/loop_llm.html").read_text(encoding="utf-8")
    assert "lz-mention-search" in Path("templates/loop_chat.html").read_text(encoding="utf-8")
    assert "lz-logs-output" in Path("templates/loop_logs.html").read_text(encoding="utf-8")
    addon = Path("lazyaddons/artex_ultra.yaml").read_text(encoding="utf-8")
    assert "tests/test_notification_hub.py" in addon


def test_asset_dsl_filters_rows_and_rejects_bad_query(isolated):
    from modules.loop import asset_dsl

    rows = [
        {"asset_id": 1, "kind": "ip", "value": "10.0.0.5", "tested": True, "parent_id": 0},
        {"asset_id": 2, "kind": "domain", "value": "app.acme.test", "tested": False, "parent_id": 1},
    ]
    assert asset_dsl.filter_rows(rows, "kind:ip") == [rows[0]]
    assert asset_dsl.filter_rows(rows, "kind:ip or kind:domain") == rows
    assert asset_dsl.filter_rows(rows, "tested:true") == [rows[0]]
    assert asset_dsl.filter_rows(rows, "value~acme") == [rows[1]]
    assert asset_dsl.filter_rows(rows, "asset_id > 1 and tested!=true") == [rows[1]]
    with pytest.raises(ValueError):
        asset_dsl.filter_rows(rows, "kind :")


def test_asset_gate_rules_support_disable_and_expiry(isolated, monkeypatch):
    monkeypatch.setattr("modules.lazy_loop._store_path", lambda name: isolated / name)
    from modules.loop import state as loop_state

    gate = loop_state.AssetGate("task-rule")
    rule = gate.add("fuzzy_domain", "example.test", "scope", "block")
    assert gate.evaluate("app.example.test")["allowed"] is False
    assert gate.set_enabled(rule["id"], "block", False) is True
    assert gate.evaluate("app.example.test")["allowed"] is True
    expired = gate.add("fuzzy_domain", "old.example.test", "expired", "block", expires_at=time.time() - 1)
    assert gate.evaluate("old.example.test")["allowed"] is True
    assert any(row["id"] == expired["id"] for row in gate.list_rules()["rules"])


def test_log_tail_ring_redacts_and_pages_by_cursor(isolated):
    import logging

    from modules.loop import log_tail

    log_tail.install()
    first = log_tail.record("INFO", "test.logger", "token=supersecret message")
    assert "supersecret" not in first["message"]
    logging.getLogger("test.logger").warning("operator warning %s", "payload")
    page = log_tail.history(limit=10, cursor=first["seq"])
    assert page["count"] >= 1
    assert any("operator warning" in item["message"] for item in page["items"])
    filtered = log_tail.history(limit=10, level="WARNING", query="operator")
    assert filtered["items"] and all(item["level"] in ("WARNING", "WARN") for item in filtered["items"])
    assert log_tail.stats()["max_lines"] == log_tail.MAX_LINES

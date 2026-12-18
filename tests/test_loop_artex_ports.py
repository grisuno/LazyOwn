"""ARTEX port contracts: goal gate, verification, scan ingest, blindspots, progress, fingerprints."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from modules import goal_gate
from modules.loop import (
    finding_fingerprint,
    finding_groups,
    finding_verification,
    observation_blindspots,
    planner_progress,
    scan_ingest,
)


def test_goal_gate_requires_target_and_objective(monkeypatch):
    monkeypatch.delenv(goal_gate.ENV_GOAL_GATE, raising=False)
    assert goal_gate.validate("short", enabled=True)
    assert goal_gate.validate("gain initial access somewhere without naming the asset and what counts as success", enabled=True)
    ok = "Exploit the upload form at http://10.0.0.5/upload and prove command execution with a uid=0 response"
    assert goal_gate.validate(ok, enabled=True) == ""
    assert goal_gate.validate("short [targetless] pure analysis", enabled=True) == ""
    assert goal_gate.validate("short", enabled=False) == ""
    with pytest.raises(ValueError):
        goal_gate.check("short", payload={"loop_goal_gate": True})


def test_goal_gate_opt_in_blocks_create_task_only_when_enabled(tmp_path, monkeypatch):
    import core.config as config
    import modules.lazy_loop as loop
    from modules.lazy_engine import LazyEngine
    from modules.loop import paths as loop_paths
    from modules.loop import state_db

    (tmp_path / "lazy").mkdir()
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path / "lazy")
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / "lazy" / name)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    monkeypatch.setattr(config, "load_payload", lambda: {"loop_fact_gate": False, "loop_goal_gate": True})
    engine = LazyEngine()
    with pytest.raises(ValueError):
        engine.create_task("short")
    created = engine.create_task("Exploit http://10.0.0.5/login and prove SQLi by extracting the users table rows reliably")
    assert created["task_id"]


def test_finding_verification_poe_and_verbatim_quotes():
    body = "HTTP/1.1 200 OK\nWelcome admin; query result: user=alice"
    verified = finding_verification.assess(3, ["query result: user=alice"], [body])
    assert verified["status"] == finding_verification.VERIFIED
    assert verified["checked_quotes"]
    low = finding_verification.assess(2, ["query result: user=alice"], [body])
    assert low["status"] == finding_verification.UNVERIFIED
    missing = finding_verification.assess(3, ["this quote is not present"], [body])
    assert missing["status"] == finding_verification.UNVERIFIED
    blocked = finding_verification.assess(3, ["some long quote here"], [])
    assert blocked["status"] == finding_verification.BLOCKED
    assert finding_verification.assess(0, [], [])["status"] == finding_verification.NOT_ASSESSED


def test_finding_service_attaches_verification_and_fingerprint(tmp_path, monkeypatch):
    import modules.lazy_loop as loop
    from modules.loop import paths as loop_paths

    (tmp_path / "lazy").mkdir()
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path / "lazy")
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / "lazy" / name)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    graph = loop.ExplorationGraph("t0001")
    activity = loop.ActivityLog("t0001")
    svc = loop.FindingService("t0001", graph, activity)
    node = svc.report(
        "SQLi login",
        summary='query result: user=alice from http://10.0.0.5/login?user=alice',
        poc="curl http://10.0.0.5/login?user=alice",
        severity="high",
        vulnclass="sqli",
        poe_level=3,
        evidence_quotes=["query result: user=alice"],
    )
    assert node.meta["verification"] == finding_verification.VERIFIED
    assert node.meta["poe_level"] == 3
    assert node.meta["fingerprint"].startswith("fp:")


def test_scan_ingest_parses_nmap_httpx_nuclei_and_bbot():
    nmap = """<?xml version='1.0'?><nmaprun><host><ports><port protocol='tcp' portid='22'><state state='open'/><service name='ssh' product='OpenSSH' version='8.9'/></port><port protocol='tcp' portid='80'><state state='closed'/></port></ports></host></nmaprun>"""
    parsed = scan_ingest.parse_text(nmap, "auto", target="10.0.0.5")
    assert parsed["format"] == "nmap"
    assert parsed["assets"][0]["value"] == "10.0.0.5:22"
    assert "OpenSSH 8.9" in parsed["facts"][0]["text"]

    httpx = '{"url":"https://app.test/login","status_code":200,"title":"Login","tech":["nginx"]}\n'
    parsed = scan_ingest.parse_text(httpx, "auto")
    assert parsed["format"] == "httpx"
    assert {row["value"] for row in parsed["assets"]} == {"https://app.test/login", "app.test"}

    nuclei = '{"template-id":"CVE-2021-1234","matched-at":"https://app.test/x","info":{"name":"Demo RCE","severity":"high","tags":["cve"]}}\n'
    parsed = scan_ingest.parse_text(nuclei, "auto")
    assert parsed["format"] == "nuclei"
    assert parsed["findings"][0]["severity"] == "high"

    bbot = '{"event_type":"DNS_NAME","data":"api.app.test"}\n{"event_type":"URL","data":"https://api.app.test/v1/users"}\n'
    parsed = scan_ingest.parse_text(bbot, "auto")
    assert parsed["format"] == "bbot"
    assert "api.app.test" in {row["value"] for row in parsed["assets"]}


def test_scan_ingest_apply_to_task_persists_assets_facts_findings(tmp_path, monkeypatch):
    import modules.lazy_loop as loop
    from modules.loop import paths as loop_paths

    (tmp_path / "lazy").mkdir()
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path / "lazy")
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / "lazy" / name)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    result = {
        "assets": [{"kind": "url", "value": "https://app.test/login", "meta": {}}],
        "facts": [{"text": "nginx detected", "meta": {"source": "test"}}],
        "findings": [{"text": "Demo RCE at https://app.test/x", "severity": "high", "meta": {}}],
    }
    counts = scan_ingest.apply_to_task("t0001", result)
    assert counts == {"assets": 1, "facts": 1, "findings": 1}
    graph = loop.ExplorationGraph("t0001")
    assert graph.list("finding")[0].meta["severity"] == "high"
    assert any(node.text == "nginx detected" for node in graph.list("fact"))


def test_observation_blindspots_suppress_resolved_scope_newest_first():
    facts = [
        SimpleNamespace(node_id=1, state="done", meta={"observation_scope": {
            "host": "app.test", "path": "/login", "method": "POST",
            "untested_dimensions": ["csrf", "lockout"],
        }}),
        SimpleNamespace(node_id=2, state="done", meta={"outcome": "negative", "observation_scope": {
            "host": "app.test", "path": "/login", "method": "POST",
            "untested_dimensions": ["rate_limit"],
        }}),
        SimpleNamespace(node_id=3, state="dismissed", meta={"observation_scope": {
            "host": "app.test", "path": "/nope", "untested_dimensions": ["x"],
        }}),
    ]
    rows = observation_blindspots.collect(facts)
    assert len(rows) == 1 and rows[0].fact_id == 2
    rendered = observation_blindspots.render(rows)
    assert "untested: rate_limit" in rendered


def test_planner_progress_transitions_and_retry_wait(tmp_path, monkeypatch):
    from modules.loop import paths as loop_paths

    (tmp_path / "lazy").mkdir()
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path / "lazy")
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / "lazy" / name)
    started = planner_progress.record("t0001", "running", "round start")
    assert started["state"] == "running"
    created = planner_progress.record_created("t0001", 2)
    assert created["state"] == "active" and created["rounds"] == 1 and created["failures"] == 0
    empty = planner_progress.record_empty_round("t0001", "nothing to dispatch")
    assert empty["state"] == "stalled" and empty["failures"] == 1
    assert planner_progress.should_wait("t0001", now=empty["updated_at"]) is True
    assert "[planning stalled]" in planner_progress.render("t0001")
    for _ in range(planner_progress.MAX_FAILURES):
        current = planner_progress.record_empty_round("t0001", "still nothing")
    assert current["state"] == "needs_attention" and current["next_check_at"] == 0.0
    reset = planner_progress.reset("t0001")
    assert reset["state"] == "idle" and reset["failures"] == 0


def test_finding_fingerprint_requires_three_axes_and_groups_duplicates():
    corpus = "SQLi at http://10.0.0.5/login?user=alice param user"
    fp = finding_fingerprint.finding_fingerprint("sqlq", corpus, asset_ids=[2, 1])
    # class token is normalized as provided; distinct class yields distinct fp
    fp_sqli = finding_fingerprint.finding_fingerprint("sqli", corpus, asset_ids=[2, 1])
    fp_sqli_other_host = finding_fingerprint.finding_fingerprint(
        "sqli", "SQLi at http://10.0.0.9/login?user=alice param user", asset_ids=[3]
    )
    assert fp_sqli and fp != fp_sqli and fp_sqli != fp_sqli_other_host
    assert finding_fingerprint.finding_fingerprint("", corpus, asset_ids=[1]) == ""
    assert finding_fingerprint.finding_fingerprint("sqli", "no endpoint here", asset_ids=[1]) == ""
    nodes = [
        SimpleNamespace(node_id=1, text="SQLi login one", meta={"vulnclass": "sqli", "fingerprint": fp_sqli, "severity": "high", "status": "pending"}),
        SimpleNamespace(node_id=2, text="SQLi login two", meta={"vulnclass": "sqli", "fingerprint": fp_sqli, "severity": "high", "status": "verified"}),
        SimpleNamespace(node_id=3, text="XSS", meta={"vulnclass": "xss", "severity": "medium", "status": "pending"}),
    ]
    grouped = finding_groups.group_findings(nodes)
    assert grouped["count"] == 2
    assert grouped["ungrouped"] == 1
    assert any(group["count"] == 2 and group["fingerprint"] == fp_sqli for group in grouped["groups"])


def test_text_protocol_preserves_poe_quotes_and_observation_scope():
    from modules.loop import worker_agentic as wa

    fact = wa._parse_text_tool(
        '{"tool": "record_fact", "text": "login negative", '
        '"observation_scope": {"host": "app.test", "path": "/login", "untested_dimensions": ["csrf"]}}'
    )
    assert fact["observation_scope"]["untested_dimensions"] == ["csrf"]
    finding = wa._parse_text_tool(
        '{"tool": "report_finding", "summary": "SQLi", "evidence": "uid=0", '
        '"poe_level": 3, "evidence_quotes": ["uid=0"]}'
    )
    assert finding["poe_level"] == 3
    assert finding["evidence_quotes"] == ["uid=0"]


def test_finding_reporting_auto_derives_poe_quotes_and_observation_scope(tmp_path, monkeypatch):
    from modules.lazy_loop import ActivityLog, ExplorationGraph, FindingService
    from modules.loop import finding_verification, observation_blindspots

    body = "HTTP/1.1 200 OK query result user=alice"
    level, quotes = finding_verification.derive_fields(0, None, [body])
    assert level == 3 and quotes and quotes[0] in body

    scope = observation_blindspots.derive_scope(
        "login negative",
        [("curl -X POST http://app.test/login", "HTTP 403 forbidden")],
    )
    assert scope["host"] == "app.test" and scope["path"] == "/login" and scope["method"] == "POST"
    assert scope["outcome"] == "negative"
    assert "csrf" in scope["untested_dimensions"]

    import modules.lazy_loop as loop
    from modules.loop import paths

    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    graph = ExplorationGraph("t1")
    node = FindingService("t1", graph, ActivityLog("t1"), None).report(
        "auto sql",
        summary=body,
        poc="curl 'http://app.test/q?id=1' -> " + body,
        severity="high",
        auto_verify=True,
    )
    assert node.meta["verification"] == finding_verification.VERIFIED
    assert node.meta["poe_level"] == 3
    assert node.meta["evidence_quotes"]
    assert loop  # keep host import explicit for parity with other graph tests

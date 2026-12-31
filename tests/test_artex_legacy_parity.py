"""Legacy/v1 ARTEX parity tests: settings, skills, logs, traffic, exploration, security v1."""

from __future__ import annotations

import io
import json
import time
import zipfile
from types import SimpleNamespace

import pytest
from flask import Flask

from modules.loop import paths, state_db


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("LAZYOWN_LOOP_DB", str(tmp_path / "loop.db"))
    monkeypatch.setenv("LAZYOWN_SKILLS_DIR", str(tmp_path / "skills"))
    state_db.reset_schema_cache()
    with paths.store_dir_override(tmp_path / "store"):
        yield tmp_path
    state_db.reset_schema_cache()


@pytest.fixture()
def client(monkeypatch):
    from lazyc2.blueprints import session_auth
    from lazyc2.blueprints.loop_admin import loop_admin_bp
    from lazyc2.blueprints.loop_agents import loop_agents_bp
    from lazyc2.blueprints.loop_api import loop_api_bp
    from lazyc2.blueprints.loop_compat import loop_compat_bp
    from lazyc2.blueprints.loop_console import loop_console_bp
    from lazyc2.blueprints.loop_security import loop_security_bp
    from lazyc2.blueprints.loop_security_v1 import loop_security_v1_bp

    monkeypatch.setattr(session_auth, "current_user", SimpleNamespace(is_authenticated=True, username="operator"))
    app = Flask(__name__)
    app.config["TESTING"] = True
    from lazyc2.security.csrf import CSRFPolicy

    app.config["LAZYOWN_CSRF_POLICY"] = CSRFPolicy()
    app.config["LAZYOWN_CSRF_ENABLED_FN"] = lambda: False
    for bp in (
        loop_api_bp,
        loop_console_bp,
        loop_admin_bp,
        loop_agents_bp,
        loop_compat_bp,
        loop_security_bp,
        loop_security_v1_bp,
    ):
        app.register_blueprint(bp)
    return app.test_client()


def _task():
    from modules.lazy_loop import TaskStore

    return TaskStore().create("test goal", "test description")


def test_settings_update_logs_active_and_stats(isolated, client, monkeypatch):
    got = client.get("/api/settings")
    assert got.status_code == 200
    assert got.get_json()["output_language"] == "en"
    assert got.get_json()["brave_key_set"] is False
    saved = client.put(
        "/api/settings",
        json={
            "output_language": "es",
            "workers": 5,
            "web_search_backend": "brave",
            "brave_search_api_key": "secret-brave",
            "web_search_proxy": "http://127.0.0.1:8080",
            "notify_digest_interval_min": 15,
        },
    )
    assert saved.status_code == 200
    payload = saved.get_json()
    assert payload["workers"] == 5 and payload["output_language"] == "es"
    assert payload["brave_key_set"] is True
    assert "secret-brave" not in json.dumps(payload)
    assert client.put("/api/settings", json={"output_language": "xx"}).status_code == 400
    assert client.put("/api/settings", json={"web_search_proxy": "ftp://bad"}).status_code == 400

    monkeypatch.setattr("modules.loop.settings.test_web_search", lambda **kwargs: {"ok": True, "backend": kwargs.get("backend"), "count": 1})
    probe = client.post("/api/settings/web-search/test", json={"web_search_backend": "brave"})
    assert probe.status_code == 200 and probe.get_json()["ok"] is True
    monkeypatch.setattr("modules.loop.settings.detect_python", lambda: "/usr/bin/python3")
    assert client.post("/api/settings/python/detect").get_json()["python_interpreter"] == "/usr/bin/python3"

    from modules.loop import log_tail

    log_tail.record("INFO", "test.logger", "hello token=supersecret")
    logs = client.get("/api/logs")
    assert logs.status_code == 200 and logs.get_json()["items"]
    assert "supersecret" not in json.dumps(logs.get_json())
    history = client.get("/api/logs/history")
    assert history.status_code == 200 and history.get_json()["items"]
    stream = client.get("/api/logs/stream")
    assert stream.status_code == 200 and b"data:" in stream.data

    from modules import selfupdate

    monkeypatch.setattr(selfupdate, "check", lambda branch="": {"ok": True, "branch": branch or "dev", "behind": 1, "ahead": 0, "head": "abc"})
    monkeypatch.setattr(selfupdate, "dirty", lambda: False)
    monkeypatch.setattr(selfupdate, "apply", lambda branch="", confirm=False: {"applied": bool(confirm), "reason": "fast-forwarded", "ok": True, "branch": branch or "dev"})
    assert client.get("/api/update/check").get_json()["has_update"] is True
    assert client.post("/api/update/apply", json={}).status_code == 400
    applied = client.post("/api/update/apply", json={"confirm": True})
    assert applied.status_code == 200 and applied.get_json()["ok"] is True
    assert client.post("/api/update/rollback").status_code == 400
    assert client.get("/api/update/stream").status_code == 200

    task = _task()
    active = client.post("/api/active", json={"task_id": task.task_id})
    assert active.status_code == 200 and active.get_json()["task_id"] == task.task_id
    stats = client.get("/api/stats").get_json()
    assert stats["tasks"] == 1 and "assets" in stats


def test_skills_filesystem_manager_and_upload(isolated, client):
    created = client.post("/api/skills", json={"name": "demo-skill", "description": "demo skill", "license": "MIT", "instructions": "Do the thing."})
    assert created.status_code == 201
    assert created.get_json()["name"] == "demo-skill"
    assert client.post("/api/skills", json={"name": "demo-skill", "description": "dup"}).status_code == 400
    assert client.post("/api/skills", json={"name": "Bad Name", "description": "x"}).status_code == 400

    listed = client.get("/api/skills").get_json()
    entry = next(row for row in listed["skills"] if row["name"] == "demo-skill")
    assert entry["description"] == "demo skill" and "SKILL.md" in entry["files"]
    assert client.get("/api/skills/demo-skill/files/SKILL.md").get_json()["content"].startswith("---")
    assert client.put("/api/skills/demo-skill/meta", json={"description": "updated", "mcps": ["lab", "sentry"]}).get_json()["meta"]["mcps"] == ["lab", "sentry"]
    assert client.post("/api/skills/demo-skill/dirs", json={"path": "scripts"}).status_code == 201
    assert client.put("/api/skills/demo-skill/files/scripts/run.sh", json={"content": "echo hi\n"}).get_json()["ok"] is True
    assert "scripts/run.sh" in client.get("/api/skills/demo-skill/files").get_json()["files"]
    assert client.get("/api/skills/demo-skill/files/../secret").status_code in (400, 404)
    assert client.delete("/api/skills/demo-skill/files/scripts/run.sh").status_code == 200

    def make_zip(entries):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            for name, content in entries.items():
                archive.writestr(name, content)
        return buf.getvalue()

    raw = make_zip({"SKILL.md": "---\nname: zipped-skill\ndescription: zip skill\n---\nBody\n"})
    uploaded = client.post("/api/skills/upload", data={"file": (io.BytesIO(raw), "skill.zip")}, content_type="multipart/form-data")
    assert uploaded.status_code == 201 and uploaded.get_json()["skill"] == "zipped-skill"
    duplicate = client.post("/api/skills/upload", data={"file": (io.BytesIO(raw), "skill.zip")}, content_type="multipart/form-data")
    assert duplicate.status_code == 400
    replaced = client.post("/api/skills/upload?overwrite=true", data={"file": (io.BytesIO(raw), "skill.zip")}, content_type="multipart/form-data")
    assert replaced.status_code == 201 and replaced.get_json()["replaced"] is True
    assert client.delete("/api/skills/zipped-skill").status_code == 200
    assert client.delete("/api/skills/demo-skill").status_code == 200
    assert client.delete("/api/skills/missing-skill").status_code == 404


def test_exploration_report_audit_chat_mcp_notify_aliases(isolated, client, monkeypatch):
    from modules.lazy_loop import ActivityLog, AssetGraph, ExplorationGraph, TrafficLog

    task = _task()
    tid = task.task_id
    graph = ExplorationGraph(tid)
    intent = graph.add_node("intent", "scan target", state="open", priority=5)
    finding = graph.add_node("finding", "SQL injection", meta={"severity": "high", "name": "SQLi", "summary": "injectable"})
    ActivityLog(tid).emit("planner", "plan", "planned scan", intent_id=intent.node_id, data={"detail": "payload"})
    AssetGraph().insert("url", "https://10.0.0.5/login", task_id=tid)

    frontier = client.get(f"/api/exploration/frontier?task={tid}").get_json()
    assert frontier["items"] and frontier["items"][0]["text"] == "scan target"
    intents = client.get(f"/api/exploration/intents?task={tid}").get_json()
    assert intents["total"] == 1
    nodes = client.get(f"/api/exploration/nodes?task={tid}&kind=finding").get_json()
    assert nodes["total"] == 1
    graph_payload = client.get(f"/api/exploration/graph?task={tid}")
    assert graph_payload.status_code == 200
    activity = client.get(f"/api/exploration/activity?task={tid}").get_json()
    assert activity["items"] and activity["cursor"] > 0
    seq = activity["items"][0]["seq"]
    detail = client.get(f"/api/exploration/activity/{seq}?task={tid}").get_json()
    assert detail["detail"] == {"detail": "payload"}
    hist = client.get(f"/api/exploration/activity/history?task={tid}").get_json()
    assert hist["snapshot_cursor"] >= seq and hist["items"]
    stream = client.get(f"/api/exploration/activity/stream?task={tid}")
    assert stream.status_code == 200 and b"data:" in stream.data
    sessions = client.get(f"/api/exploration/main-sessions?task={tid}").get_json()
    assert sessions["sessions"]
    created = client.post(f"/api/exploration/main-session/new?task={tid}")
    assert created.status_code == 200 and created.get_json()["session"].startswith("main")

    findings = client.get("/api/exploration/findings").get_json()
    assert findings["total"] == 1 and findings["findings"][0]["name"] == "SQLi"
    detail_finding = client.get(f"/api/exploration/findings/{tid}:{finding.node_id}").get_json()
    assert detail_finding["finding"]["name"] == "SQLi"
    tokens = client.get(f"/api/exploration/tokens?task={tid}")
    assert tokens.status_code == 200

    report = client.get(f"/api/report?task={tid}")
    assert report.status_code == 200 and b"SQL injection" in report.data
    audit = client.get(f"/api/audit?task={tid}")
    assert audit.status_code == 200 and "entries" in audit.get_json()
    assert client.post("/api/gc").get_json()["removed"] == 0
    coverage = client.get(f"/api/tasks/{tid}/coverage")
    assert coverage.status_code == 200 and coverage.get_json()["enabled"] is True

    chat = client.post("/api/chat", json={"task": tid, "message": "status?", "hint": "look at login"})
    assert chat.status_code == 200 and chat.get_json()["answer"]
    mentioned = client.get("/api/chat/mentions?kind=finding&q=SQLi")
    assert mentioned.status_code == 200

    assert client.get("/api/mcp").status_code == 200
    assert client.post("/api/mcp", json={"id": "lab", "name": "Lab", "transport": "http", "url": "http://127.0.0.1:9999/mcp"}).status_code == 200
    assert client.get("/api/mcp/lab/tools").status_code == 200
    assert client.delete("/api/mcp/lab").get_json()["deleted"] is True

    from modules import notification_hub

    assert client.get("/api/notify/meta").status_code == 200
    assert client.get("/api/notify/channels").status_code == 200
    channel = client.post("/api/notify/channels", json={"name": "hook", "kind": "webhook", "config": {"url": "https://example.invalid/hook"}})
    assert channel.status_code == 200
    cid = channel.get_json()["channel"]["id"]
    assert client.patch(f"/api/notify/channels/{cid}", json={"enabled": False}).status_code == 200
    assert client.get("/api/notify/deliveries").status_code == 200
    assert client.delete(f"/api/notify/channels/{cid}").status_code == 200
    assert notification_hub.list_channels() == []

    row = TrafficLog(tid).record("bash", "curl https://10.0.0.5/login", "HTTP/1.1 200 OK", {"host": "10.0.0.5", "method": "GET", "path": "/login", "status": "200"})
    traffic = client.get(f"/api/traffic?task={tid}").get_json()
    assert traffic["enabled"] is True and traffic["total"] >= 1
    hosts = client.get("/api/traffic/hosts").get_json()
    assert any(item["host"] == "10.0.0.5" for item in hosts["hosts"])
    exchange = client.get(f"/api/traffic/exchange?id={row['digest']}&task={tid}").get_json()
    assert exchange["exchange"]["host"] == "10.0.0.5"
    assert client.get(f"/api/traffic/blob?hash={row['digest']}&task={tid}").status_code == 200

    finding_traffic = client.get(f"/api/exploration/findings/{tid}:{finding.node_id}/traffic")
    assert finding_traffic.status_code == 200 and finding_traffic.get_json()["bindings"] == []
    bound = client.post(
        f"/api/exploration/findings/{tid}:{finding.node_id}/traffic",
        json={"traffic_refs": [{"digest": row["digest"], "role": "proof", "note": "login"}]},
    )
    assert bound.status_code == 200 and bound.get_json()["bound"] == 1
    items = bound.get_json()["bindings"]
    assert items[0]["role"] == "proof"
    assert client.get(f"/api/exploration/findings/{tid}:{finding.node_id}/traffic/{row['digest']}").status_code == 200
    assert client.get(f"/api/exploration/findings/{tid}:{finding.node_id}/traffic/{row['digest']}/body").status_code == 200
    assert client.patch(
        f"/api/exploration/findings/{tid}:{finding.node_id}/traffic/{row['digest']}",
        json={"role": "verification", "note": "updated"},
    ).get_json()["bindings"][0]["role"] == "verification"
    assert client.put(
        f"/api/exploration/findings/{tid}:{finding.node_id}/traffic/order",
        json={"binding_ids": [row["digest"]]},
    ).status_code == 200
    assert client.delete(f"/api/exploration/findings/{tid}:{finding.node_id}/traffic/{row['digest']}").get_json()["bindings"] == []

    assert client.delete("/api/traffic?host=10.0.0.5").get_json()["deleted"] >= 1
    assert client.delete("/api/traffic/all").get_json()["deleted"] == 0


def _operator_admin():
    from modules.loop import rbac

    if rbac.account_role("operator") != "admin":
        rbac.register_account("operator", "admin")


def test_security_v1_intel_users_policy_audit_lab_validation_and_evolution(isolated, client):
    _operator_admin()
    from modules.loop import rbac

    source = client.post(
        "/api/v1/security/sources",
        json={"name": "local-rules", "source_type": "manual", "source_uri": "file://rules", "license": "MIT", "trust_level": "trusted"},
    )
    assert source.status_code == 201
    feed_id = source.get_json()["id"]
    assert client.get("/api/v1/security/sources").get_json()["sources"]
    assert client.post(f"/api/v1/security/sources/{feed_id}/enabled", json={"enabled": False}).get_json()["enabled"] is False
    assert client.post(f"/api/v1/security/sources/{feed_id}/enabled", json={"enabled": True}).get_json()["enabled"] is True

    sigma = "title: Test Rule\ndetection:\n  selection:\n    CommandLine: 'benignmarker'\n  condition: selection\n"
    synced = client.post(f"/api/v1/security/sources/{feed_id}/sync", json={"documents": [sigma]})
    assert synced.status_code == 200 and synced.get_json()["imported"] == 1
    assert client.get(f"/api/v1/security/sources/{feed_id}/sync-runs").get_json()["runs"]
    rules = client.get("/api/v1/security/rules").get_json()["rules"]
    assert rules
    rule_id = rules[0]["id"]
    assert client.get(f"/api/v1/security/rules/{rule_id}").get_json()["versions"]
    assert client.get(f"/api/v1/security/rules/{rule_id}/versions/1").status_code == 200
    assert client.post(f"/api/v1/security/rules/{rule_id}/transition", json={"status": "validated"}).get_json()["status"] == "validated"
    assert client.post(f"/api/v1/security/rules/{rule_id}/transition", json={"status": "active"}).get_json()["status"] == "active"
    assert client.post(f"/api/v1/security/rules/{rule_id}/rollback", json={"version": 1}).status_code == 200

    malformed = client.post("/api/v1/security/rules/import", json={"source_id": feed_id, "content": "not a sigma rule", "format": "sigma"})
    assert malformed.status_code in (200, 201)
    imports = client.get("/api/v1/security/imports?status=pending").get_json()["imports"]
    if imports:
        rejected = client.post(f"/api/v1/security/imports/{imports[0]['id']}/reject", json={})
        assert rejected.status_code == 400
        rejected = client.post(f"/api/v1/security/imports/{imports[0]['id']}/reject", json={"reason": "bad rule"})
        assert rejected.status_code == 200
    indicators = client.post("/api/v1/security/indicators/import", json={"source_id": feed_id, "indicators": [{"type": "ipv4", "value": "198.51.100.7"}]})
    assert indicators.status_code == 201 and indicators.get_json()["imported"] == 1
    assert client.get("/api/v1/security/indicators?type=ipv4").get_json()["indicators"]
    stix = {"type": "bundle", "id": "bundle--1", "objects": [{"type": "indicator", "id": "indicator--1", "name": "stix-ip", "pattern": "[ipv4-addr:value = '203.0.113.9']"}]}
    stix_import = client.post("/api/v1/security/stix/import", json={"source_id": feed_id, "content": json.dumps(stix)})
    assert stix_import.status_code == 201
    assert client.get("/api/v1/security/stix/objects").get_json()["objects"]

    users = client.get("/api/v1/security/users").get_json()["users"]
    assert any(row["name"] == "operator" for row in users)
    created = client.post("/api/v1/security/users", json={"username": "alice", "password": "password123", "role": "analyst" if False else "viewer"})
    assert created.status_code == 201
    assert client.post("/api/v1/security/users", json={"username": "alice", "password": "password123", "role": "viewer"}).status_code == 409
    alice_id = created.get_json()["id"]
    assert client.patch(f"/api/v1/security/users/{alice_id}", json={"role": "operator", "enabled": True}).get_json()["role"] == "operator"
    assert client.post(f"/api/v1/security/users/{alice_id}/password", json={"password": "newpassword1"}).get_json()["ok"] is True
    assert rbac.verify_password("alice", "newpassword1") is True
    assert client.delete(f"/api/v1/security/users/{alice_id}").get_json()["removed"] is True

    policy = client.get("/api/v1/security/policy")
    assert policy.status_code == 200
    updated_policy = client.put("/api/v1/security/policy", json={"mode": "warn", "pause_threshold": 0.75})
    assert updated_policy.status_code == 200 and updated_policy.get_json()["mode"] == "warn"
    assert client.get("/api/v1/security/decisions").status_code == 200
    assert client.get("/api/v1/security/decisions/summary").status_code == 200
    stop = client.post("/api/v1/security/emergency-stop", json={"stop": True, "reason": "test"})
    assert stop.status_code == 200 and stop.get_json()["emergency_stop"] is True
    assert client.post("/api/v1/security/emergency-stop", json={"stop": False}).get_json()["emergency_stop"] is False

    task = _task()
    from modules import loop_audit

    loop_audit.LoopAudit(task.task_id).record("test.event", actor="operator", detail="hello")
    events = client.get(f"/api/v1/security/events?task={task.task_id}")
    assert events.status_code == 200 and events.get_json()["events"]
    assert client.get(f"/api/v1/security/tasks/{task.task_id}/timeline").get_json()["events"]
    assert client.get(f"/api/v1/security/events/verify?task={task.task_id}").status_code == 200
    assert client.get(f"/api/v1/security/events/export?task={task.task_id}&format=jsonl").status_code == 200
    assert client.get(f"/api/v1/security/events/export?task={task.task_id}&format=csv").status_code == 200
    assert client.get("/api/v1/security/events/health").get_json()["enabled"] is True

    scenarios = client.get("/api/v1/security/lab/scenarios").get_json()["scenarios"]
    assert scenarios
    custom = client.post(
        "/api/v1/security/lab/scenarios",
        json={"name": "custom allow scan", "category": "false_positive", "tool": "Bash", "text": "nmap -sT 10.0.0.5", "expected_action": "allow", "expected_min_risk": "none"},
    )
    assert custom.status_code == 201
    sid = custom.get_json()["id"]
    assert client.post(f"/api/v1/security/lab/scenarios/{sid}/enabled", json={"enabled": True}).status_code == 200
    ran = client.post(f"/api/v1/security/lab/scenarios/{sid}/run")
    assert ran.status_code == 200 and ran.get_json()["status"] in {"pass", "fail"}
    assert client.get("/api/v1/security/lab/runs").get_json()["runs"]
    assert client.post("/api/v1/security/lab/run-all").status_code == 200
    assert client.get("/api/v1/security/lab/summary").get_json()["runs"] >= 1

    now = time.time() + 1
    plan_resp = client.post(
        "/api/v1/security/validation/plans",
        json={
            "name": "authorized validation",
            "owner": "operator",
            "asset_scope": "10.0.0.5",
            "window_start": now - 300,
            "window_end": now + 3600,
            "stop_conditions": "stop on unexpected alert",
            "cases": [{"name": "case-a", "technique": "T1059", "expected_alert": True}],
        },
    )
    assert plan_resp.status_code == 201
    plan_id = plan_resp.get_json()["id"]
    assert client.get(f"/api/v1/security/validation/plans/{plan_id}/cases").get_json()["cases"]
    assert client.post(f"/api/v1/security/validation/plans/{plan_id}/cases", json={"name": "case-b", "technique": "T1086"}).status_code == 201
    approved = client.post(f"/api/v1/security/validation/plans/{plan_id}/approve", json={})
    assert approved.status_code == 200 and approved.get_json()["status"] == "approved"
    run_resp = client.post(f"/api/v1/security/validation/plans/{plan_id}/run", json={})
    assert run_resp.status_code == 201
    run_id = run_resp.get_json()["id"]
    imported = client.post(
        f"/api/v1/security/validation/runs/{run_id}/results",
        json={"notes": "ok", "results": [{"case": "case-a", "observed": True, "latency_ms": 12, "evidence": "alert id 1"}, {"case": "case-b", "observed": True, "latency_ms": 15}]},
    )
    assert imported.status_code == 200 and imported.get_json()["accepted"] == 2 and imported.get_json()["status"] == "completed"
    report = client.get(f"/api/v1/security/validation/runs/{run_id}/report")
    assert report.status_code == 200 and report.get_json()["metrics"]["total"] == 2
    assert client.get(f"/api/v1/security/validation/plans/{plan_id}/runs").get_json()["runs"]
    assert client.post(f"/api/v1/security/validation/runs/{run_id}/cancel", json={}).status_code == 400

    finding_resp = client.post(
        "/api/v1/security/findings",
        json={"title": "missed case", "detail": "detector missed T1059", "severity": "high", "source_type": "manual", "confidence": 0.8},
    )
    assert finding_resp.status_code == 201
    finding_id = finding_resp.get_json()["id"]
    assert client.get("/api/v1/security/findings?status=open").get_json()["findings"]
    proposal_resp = client.post(
        "/api/v1/security/proposals",
        json={"finding_id": finding_id, "title": "improve rule", "root_cause": "weak selector", "change_summary": "tighten match", "test_plan": "rerun validation", "rollback_plan": "restore previous rule", "risk_level": "low"},
    )
    assert proposal_resp.status_code == 201
    proposal_id = proposal_resp.get_json()["id"]
    assert client.get("/api/v1/security/proposals").get_json()["proposals"]
    assert client.post(f"/api/v1/security/proposals/{proposal_id}/approve", json={}).status_code == 200
    gate = client.post(f"/api/v1/security/proposals/{proposal_id}/gate", json={})
    assert gate.status_code == 200 and "passed" in gate.get_json(), gate.get_json()
    assert gate.get_json()["passed"] is True, [r for r in gate.get_json()["lab"]["results"] if not r["passed"]]
    assert client.get(f"/api/v1/security/proposals/{proposal_id}/gate").status_code == 200
    release = client.post("/api/v1/security/releases", json={"proposal_id": proposal_id, "version": "1"})
    assert release.status_code == 201, release.get_json()
    version = release.get_json()["version"]
    assert client.get("/api/v1/security/releases").get_json()["releases"]
    verified = client.get(f"/api/v1/security/releases/{version}/verify").get_json()
    assert verified["ok"] is True
    assert client.get(f"/api/v1/security/releases/{version}/package").status_code == 200
    assert client.get("/api/v1/security/release-key").status_code == 200
    assert client.post("/api/v1/security/release-key/rotate", json={"reason": "rotate"}).status_code == 200
    assert client.post(f"/api/v1/security/releases/{version}/rollback", json={"reason": "rollback"}).status_code == 200
    assert client.get("/api/v1/security/findings/from-validation/nope").status_code in (404, 405)
    assert client.post("/api/v1/security/findings/from-validation/999", json={}).status_code == 404


def test_route_map_legacy_and_v1():
    from pathlib import Path

    from lazyc2.blueprints import loop_compat_bp, loop_console_bp, loop_security_v1_bp

    app = Flask(__name__)
    app.register_blueprint(loop_compat_bp)
    app.register_blueprint(loop_security_v1_bp)
    app.register_blueprint(loop_console_bp)
    rules = {(rule.rule, method) for rule in app.url_map.iter_rules() for method in rule.methods}
    for path in (
        "/api/settings",
        "/api/update/check",
        "/api/logs",
        "/api/traffic",
        "/api/exploration/frontier",
        "/api/skills",
        "/api/chat",
        "/api/notify/meta",
        "/api/mcp",
        "/loop/settings",
    ):
        assert any(rule == path for rule, _method in rules), path
    assert Path("templates/loop_settings.html").is_file()
    for path in (
        "/api/v1/security/sources",
        "/api/v1/security/users",
        "/api/v1/security/policy",
        "/api/v1/security/events",
        "/api/v1/security/lab/scenarios",
        "/api/v1/security/validation/plans",
        "/api/v1/security/findings",
        "/api/v1/security/proposals",
        "/api/v1/security/releases",
    ):
        assert any(rule == path for rule, _method in rules), path

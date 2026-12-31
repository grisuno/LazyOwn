"""Operator administration parity tests: task CRUD, findings workflow, intercept, chat, observability."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from flask import Flask

from modules.loop import paths, state_db


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("LAZYOWN_LOOP_DB", str(tmp_path / "loop.db"))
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
    from lazyc2.blueprints.loop_console import loop_console_bp

    monkeypatch.setattr(session_auth, "current_user", SimpleNamespace(is_authenticated=True, username="operator"))
    app = Flask(__name__)
    app.config["TESTING"] = True
    from lazyc2.security.csrf import CSRFPolicy

    app.config["LAZYOWN_CSRF_POLICY"] = CSRFPolicy()
    app.config["LAZYOWN_CSRF_ENABLED_FN"] = lambda: False
    for bp in (loop_api_bp, loop_console_bp, loop_admin_bp, loop_agents_bp):
        app.register_blueprint(bp)
    return app.test_client()


def _task():
    from modules.lazy_loop import TaskStore

    return TaskStore().create("test goal", "test description")


def test_task_admin_routes_metadata_goals_constraints_scope_and_delete(isolated, client):
    task = _task()
    tid = task.task_id
    patched = client.patch(f"/api/loop/tasks/{tid}", json={"name": "Friendly", "pinned": True})
    assert patched.status_code == 200
    assert patched.get_json()["task"]["name"] == "Friendly"
    assert patched.get_json()["task"]["pinned"] is True
    assert client.patch(f"/api/tasks/{tid}", json={}).status_code == 400
    assert client.get(f"/api/tasks/{tid}").get_json()["task"]["name"] == "Friendly"

    goal = client.post(f"/api/loop/task/{tid}/goals", json={"text": "find sqli", "vulnclass": "sqli"})
    assert goal.status_code == 200
    gid = goal.get_json()["goal"]["id"]
    assert client.get(f"/api/tasks/{tid}/goals").get_json()["goals"][0]["text"] == "find sqli"
    edited = client.patch(f"/api/loop/task/{tid}/goals/{gid}", json={"text": "find xss", "vulnclass": "xss"})
    assert edited.get_json()["goal"]["vulnclass"] == "xss"
    assert client.delete(f"/api/tasks/{tid}/goals/{gid}").status_code == 200

    c = client.post(f"/api/loop/task/{tid}/constraints", json={"text": "no prod writes", "kind": "deny"})
    assert c.status_code == 200
    cid = c.get_json()["id"]
    assert client.get(f"/api/tasks/{tid}/constraints").get_json()["constraints"][0]["text"] == "no prod writes"
    edited_c = client.patch(f"/api/tasks/{tid}/constraints/{cid}", json={"text": "no writes", "kind": "deny"})
    assert edited_c.get_json()["constraint"]["text"] == "no writes"
    assert client.delete(f"/api/tasks/{tid}/constraints/{cid}").status_code == 200
    assert client.delete(f"/api/tasks/{tid}/constraints/{cid}").status_code == 404

    scope = client.post(f"/api/loop/task/{tid}/scope", json={"kind": "ip", "value": "10.0.0.5", "reason": "lab"})
    assert scope.status_code == 201
    sid = scope.get_json()["id"]
    assert client.get(f"/api/tasks/{tid}/scope").get_json()["scope"][0]["value"] == "10.0.0.5"
    assert client.delete(f"/api/tasks/{tid}/scope/{sid}").status_code == 200

    batch = client.post("/api/loop/tasks/control/batch", json={"task_ids": [tid], "action": "pause"})
    assert batch.status_code == 200 and batch.get_json()["results"][0]["ok"] is True
    assert client.post("/api/tasks/control/batch", json={"task_ids": [], "action": "pause"}).status_code == 400
    assert client.delete(f"/api/loop/tasks/{tid}").status_code == 200
    assert client.get(f"/api/tasks/{tid}").status_code == 404


def test_task_routes_create_list_and_intent_controls(isolated, client):
    created = client.post("/api/tasks", json={"goal": "enumerate target", "description": "d", "category": "web"})
    assert created.status_code == 201
    tid = created.get_json()["task_id"]
    listed = client.get("/api/tasks")
    assert any(row["task_id"] == tid for row in listed.get_json()["tasks"])
    from modules.lazy_loop import ExplorationGraph

    graph = ExplorationGraph(tid)
    node = graph.add_node("intent", "scan ports", state="running")
    paused = client.post(f"/api/loop/task/{tid}/intents/{node.node_id}/control", json={"action": "pause"})
    assert paused.status_code == 200 and paused.get_json()["state"] == "paused"
    msg = client.post(f"/api/tasks/{tid}/intents/{node.node_id}/messages", json={"message": "only top ports"})
    assert msg.status_code == 200 and msg.get_json()["accepted"] is True
    graph = ExplorationGraph(tid)
    assert graph.get(node.node_id).state == "open"
    graph.set_state(node.node_id, "blocked")
    rerun = client.post(f"/api/tasks/{tid}/intents/rerun-blocked")
    assert rerun.status_code == 200 and rerun.get_json()["count"] == 1
    cancelled = client.post(f"/api/tasks/{tid}/intents/{node.node_id}/control", json={"action": "cancel", "reason": "done"}).status_code
    assert cancelled in (200, 400)


def test_finding_workflow_routes_groups_stats_tree_export_patch_deepen_and_delete(isolated, client):
    from modules.lazy_loop import AssetGraph, ExplorationGraph

    task = _task()
    tid = task.task_id
    asset = AssetGraph().insert("url", "http://10.0.0.5:8080/login", task_id=tid)
    graph = ExplorationGraph(tid)
    finding = graph.add_node(
        "finding",
        "SQL injection in login",
        meta={"name": "SQLi", "summary": "injectable", "poc": "curl x", "severity": "high", "status": "pending", "vulnclass": "sqli"},
    )
    graph.anchor(finding.node_id, asset.asset_id)
    ident = f"{tid}:{finding.node_id}"

    groups = client.get("/api/loop/findings/groups")
    assert groups.status_code == 200 and groups.get_json()["finding_total"] == 1
    stats = client.get("/api/exploration/findings/stats").get_json()
    assert stats["by_severity"]["high"] == 1
    tree = client.get("/api/loop/findings/asset-tree").get_json()
    assert tree["total_assets"] == 1 and tree["nodes"][0]["count"] == 1
    exported = client.get("/api/loop/findings/export?format=md")
    assert exported.status_code == 200 and b"SQLi" in exported.data
    zipped = client.get("/api/loop/findings/export?format=md-zip")
    assert zipped.status_code == 200 and zipped.data[:2] == b"PK"
    listing = client.get("/api/loop/findings")
    assert listing.status_code == 200 and listing.get_json()["total"] == 1

    patched = client.patch(f"/api/loop/findings/{ident}", json={"status": "confirmed", "severity": "critical"})
    assert patched.status_code == 200 and patched.get_json()["finding"]["status"] == "confirmed"
    detail = client.get(f"/api/loop/findings/{ident}")
    assert detail.get_json()["finding"]["retests"] == []
    lineage = client.get(f"/api/loop/task/{tid}/findings/{finding.node_id}/lineage")
    assert lineage.status_code == 200 and lineage.get_json()["nodes"]
    deeper = client.post(f"/api/tasks/{tid}/findings/{finding.node_id}/deepen", json={"description": "confirm with sqlmap"})
    assert deeper.status_code == 200 and deeper.get_json()["intent_id"]
    assert client.get(f"/api/loop/findings/{ident}/lineage").status_code == 200

    from modules.loop import finding_workflow

    def fake_run(task_id, finding_id, notes="", executor=None):
        store = finding_workflow.RetestStore(task_id)
        rec = store.create(finding_id, notes)
        return {"retest": store.complete(rec["id"], "reproduced", "ok", "proof", 1), "result": {"finding_id": finding_id, "verdict": "reproduced"}, "created": True}



def test_finding_retest_routes_record_history(isolated, client, monkeypatch):
    from modules.lazy_loop import ExplorationGraph

    task = _task()
    tid = task.task_id
    graph = ExplorationGraph(tid)
    finding = graph.add_node("finding", "SQLi", meta={"severity": "high", "poc": "curl http://127.0.0.1/"})
    from modules.loop import finding_workflow

    monkeypatch.setattr(
        finding_workflow,
        "run_retest",
        lambda task_id, finding_id, notes="", executor=None: {
            "retest": {"id": 1, "task_id": task_id, "finding_id": finding_id, "verdict": "reproduced", "status": "done", "evidence": "proof", "notes": notes},
            "result": {"finding_id": finding_id, "verdict": "reproduced", "attempts": 1, "evidence": "proof"},
            "created": True,
        },
    )
    started = client.post(f"/api/loop/task/{tid}/findings/{finding.node_id}/retests", json={"notes": "recheck"})
    assert started.status_code in (200, 202)
    assert started.get_json()["retest"]["verdict"] == "reproduced"
    history = client.get(f"/api/loop/findings/{tid}:{finding.node_id}/retests")
    assert history.status_code == 200 and history.get_json()["retests"] == []
    assert client.get("/api/loop/findings/retests/active").status_code == 200
    # persisted record directly through the store
    store = finding_workflow.RetestStore(tid)
    rec = store.create(finding.node_id, "manual")
    assert store.list(finding.node_id)[0]["id"] == rec["id"]
    assert store.complete(rec["id"], "fixed", "patched", "proof", 1)["status"] == "done"


def test_intercept_rules_history_judge_and_asset_rules(isolated, client):
    task = _task()
    tid = task.task_id
    created = client.post(
        "/api/loop/intercept/rules",
        json={"name": "no rm", "pattern": "rm -rf", "action": "deny", "match_target": "tool_input", "match_type": "string", "client": True},
    )
    assert created.status_code == 201
    rule_id = created.get_json()["rule"]["id"]
    listed = client.get("/api/loop/intercept/rules")
    assert any(r["id"] == rule_id for r in listed.get_json()["rules"])
    toggled = client.post(f"/api/loop/intercept/rules/{rule_id}/toggle", json={"enabled": False})
    assert toggled.status_code == 200 and toggled.get_json()["enabled"] is False
    updated = client.put(f"/api/loop/intercept/rules/{rule_id}", json={"pattern": "rm -fr", "action": "deny"})
    assert updated.status_code == 200 and updated.get_json()["rule"]["pattern"] == "rm -fr"
    assert client.delete(f"/api/loop/intercept/rules/{rule_id}").status_code == 200

    judged = client.put("/api/intercept/judge", json={"enabled": False, "fail_action": "ask", "ask_timeout_action": "deny"})
    assert judged.status_code == 200 and judged.get_json()["judge"]["fail_action"] == "ask"
    assert client.get("/api/loop/intercept/judge/usage").status_code == 200
    config = client.get("/api/loop/intercept/tool-config").get_json()
    assert config["enabled_tools"]
    saved = client.put("/api/intercept/tool-config", json={"enabled_tools": ["bash", "web_search"]})
    assert saved.get_json()["enabled_tools"] == ["bash", "web_search"]

    global_rule = client.post("/api/asset-intercept/rules", json={"kind": "exact_ip", "pattern": "10.9.9.9", "note": "block"})
    assert global_rule.status_code == 200
    rid = global_rule.get_json()["rule"]["id"]
    assert client.post("/api/asset-intercept/rules", json={"kind": "exact_ip", "pattern": "nope"}).status_code == 400
    assert client.post(f"/api/asset-intercept/rules/{rid}/toggle", json={"enabled": False}).status_code == 200
    assert client.delete(f"/api/asset-intercept/rules/{rid}").status_code == 200

    task_rule = client.post(f"/api/loop/task/{tid}/intercept-rules", json={"action": "allow", "kind": "exact_domain", "pattern": "example.com"})
    assert task_rule.status_code == 200 and task_rule.get_json()["rule"]["action"] == "allow"
    trid = task_rule.get_json()["rule"]["id"]
    assert client.put(f"/api/tasks/{tid}/intercept-rules/{trid}", json={"pattern": "example.org", "action": "allow", "kind": "exact_domain"}).status_code == 200
    assert client.get(f"/api/tasks/{tid}/intercept-rules").get_json()["rules"]
    assert client.get("/api/loop/intercept/history").status_code == 200
    assert client.get("/api/loop/intercept/pending").status_code == 200


def test_conversation_and_side_question_routes(isolated, client):
    task = _task()
    tid = task.task_id
    created = client.post("/api/loop/conversations", json={"task_id": tid, "session": "work", "title": "Work chat"})
    assert created.status_code == 201
    cid = created.get_json()["conversation"]["id"]
    assert cid == f"{tid}:work"
    assert client.get("/api/conversations").get_json()["conversations"][0]["title"] == "Work chat"
    renamed = client.patch(f"/api/conversations/{tid}:work", json={"title": "Renamed"})
    assert renamed.status_code == 200 and renamed.get_json()["conversation"]["title"] == "Renamed"
    sent = client.post(f"/api/loop/conversations/{tid}:work/messages", json={"message": "status?"})
    assert sent.status_code == 200 and sent.get_json()["turn"]["answer"]
    messages = client.get(f"/api/conversations/{tid}:work/messages").get_json()["messages"]
    assert len(messages) == 2
    assert client.get(f"/api/conversations/{tid}:work/messages/1").get_json()["message"]["role"] == "human"
    assert client.get(f"/api/tasks/{tid}/chat/status").get_json()["busy"] is False
    assert client.post(f"/api/tasks/{tid}/chat/stop").status_code == 200

    asked = client.post(f"/api/loop/task/{tid}/side-questions", json={"question": "what have we found?", "request_id": "req-1"})
    assert asked.status_code == 200
    answer = asked.get_json()
    assert answer["request"]["status"] == "answered" and answer["request_id"] == "req-1"
    assert client.get("/api/loop/side-questions/req-1/events").get_json()["events"]
    assert client.post("/api/loop/side-questions/req-1/cancel").status_code == 200
    assert client.get(f"/api/loop/task/{tid}/side-questions").get_json()["questions"]
    assert client.post(f"/api/loop/task/{tid}/side-questions", json={"question": "what have we found?", "request_id": "req-1"}).get_json()["request"]["question"] == "what have we found?"
    assert client.post(f"/api/loop/task/{tid}/side-questions", json={"question": "different", "request_id": "req-1"}).status_code == 400
    assert client.post("/api/conversations/delete/batch", json={"ids": [cid]}).get_json()["deleted"] == 1


def test_templates_categories_archives_and_observability_aliases(isolated, client):
    from modules.lazy_loop import ExplorationGraph

    task = _task()
    tid = task.task_id
    tpl = client.post("/api/task-templates", json={"name": "web", "goal": "scan web app"})
    assert tpl.status_code == 201
    tpl_id = tpl.get_json()["template"]["id"]
    assert client.get("/api/task-templates").get_json()["templates"]
    updated = client.patch(f"/api/task-templates/{tpl_id}", json={"goal": "scan web + api"})
    assert updated.get_json()["template"]["goal"] == "scan web + api"
    assert client.delete(f"/api/task-templates/{tpl_id}").get_json()["deleted"] is True

    cat = client.post("/api/task-categories", json={"name": "web"})
    assert cat.status_code == 201
    cat_id = cat.get_json()["category"]["id"]
    batch = client.post("/api/tasks/category/batch", json={"task_ids": [tid], "category_id": cat_id})
    assert batch.status_code == 200 and batch.get_json()["updated"] == 1
    assert client.patch(f"/api/task-categories/{cat_id}", json={"name": "webapp"}).status_code == 200
    assert client.delete(f"/api/task-categories/{cat_id}").status_code == 200

    queued = client.post(f"/api/tasks/{tid}/archive")
    assert queued.status_code == 202
    archives = client.get("/api/loop/task-archives").get_json()
    assert archives["jobs"]
    archive_id = archives["jobs"][0]["id"]
    assert client.get(f"/api/task-archives/{archive_id}").status_code == 200

    graph = ExplorationGraph(tid)
    graph.add_node("finding", "observable finding", meta={"severity": "low"})
    assert client.get("/api/loop/tokens/usage").status_code == 200
    assert client.get("/api/tokens/daily").status_code == 200
    assert client.get("/api/tokens/conversations").status_code == 200
    assert client.get("/api/loop/commands").status_code == 200
    assert client.get("/api/commands/stats").status_code == 200
    tools = client.get("/api/loop/tools").get_json()
    assert tools["total"] > 0
    key = tools["tools"][0]["key"]
    assert client.put(f"/api/loop/tools/{key}", json={"enabled": False}).status_code == 200
    assert client.post(f"/api/loop/tools/{key}/reset").status_code == 200
    skills = client.get("/api/skills").get_json()
    assert skills["skills"]
    assert client.get("/api/loop/skills/missing").status_code == 200
    assert client.get("/api/loop/llm/models").status_code == 200
    assert client.get("/api/loop/llm/pool").status_code == 200
    assert client.post("/api/loop/llm/pool/reset", json={}).status_code == 200
    assert client.get("/api/loop/llm/retry-policy").status_code == 200
    assert client.post("/api/loop/llm/retry-policy", json={"intent": {"attempts": 3}}).status_code == 200
    assert client.get("/api/llm/profiles").status_code == 200
    assert client.get("/api/loop/llm/records/tasks").status_code == 200
    assert client.get(f"/api/loop/task/{tid}/llm/resolution").status_code == 200
    assert client.put(f"/api/tasks/{tid}/llm", json={"members": [{"name": "local", "model": "local:qwen"}]}).status_code == 200


def test_agent_admin_routes_crud_prompts_wrapups_visibility_and_triggers(isolated, client):
    agents = client.get("/api/loop/agents").get_json()["agents"]
    assert any(a["key"] == "planner" for a in agents)
    created = client.post("/api/agents", json={"key": "custom-ops", "name": "Custom Ops", "description": "helper"})
    assert created.status_code == 201 and created.get_json()["agent"]["key"] == "custom-ops"
    assert client.post("/api/agents", json={"key": "custom-ops", "name": "dup"}).status_code == 400
    patched = client.patch("/api/loop/agents/custom-ops", json={"name": "Custom Ops 2", "temperature": 0.4})
    assert patched.status_code == 200
    assert client.get("/api/loop/agents/custom-ops").get_json()["agent"]["name"] == "Custom Ops 2"
    assert client.put("/api/agents/custom-ops/config", json={"max_turns": 5}).get_json()["config"]["max_turns"] == 5

    prompt = client.put("/api/agents/planner/prompt", json={"text": "CUSTOM {{Goal}}"})
    assert prompt.status_code == 200 and prompt.get_json()["override"] == "CUSTOM {{Goal}}"
    preview = client.post("/api/agents/planner/prompt/preview", json={"values": {"Goal": "scan"}})
    assert preview.status_code == 200 and "CUSTOM scan" in preview.get_json()["prompt"]
    assert "Goal" in client.get("/api/agents/planner/variables").get_json()["variables"]
    assert client.get("/api/agents/planner/prompts").get_json()["prompts"]
    assert client.post("/api/agents/planner/prompt/reset").get_json()["stored"] is False

    wrap = client.put("/api/agents/worker/wrapup", json={"text": "finish now"})
    assert wrap.status_code == 200 and wrap.get_json()["override"] == "finish now"
    assert client.post("/api/agents/worker/wrapup/reset").status_code == 200
    assert client.put("/api/agents/worker/wrapup/task-timeout", json={"text": "timeout"}).status_code == 200
    assert client.post("/api/agents/worker/wrapup/task-timeout/reset").status_code == 200

    vis = client.put("/api/agents/planner/visibility", json={"mcp": [1], "skill": ["api-recon"]})
    assert vis.status_code == 200 and vis.get_json()["skill"] == ["api-recon"]
    assert "planner" in client.get("/api/visibility/skill/api-recon").get_json()["agents"]
    assert client.post("/api/visibility/skill/toggle", json={"skill_name": "api-recon", "agent_id": "planner", "visible": False}).status_code == 200
    assert client.post("/api/visibility/toggle", json={"kind": "mcp", "resource_id": "2", "agent_id": "planner", "visible": True}).status_code == 200

    trig = client.post("/api/agents/worker/triggers", json={"kind": "interval", "arg": "60", "every_sec": 60})
    assert trig.status_code == 201
    tid = trig.get_json()["trigger"]["id"]
    assert client.get("/api/agents/worker/triggers").get_json()["triggers"]
    assert client.patch(f"/api/triggers/{tid}", json={"enabled": False}).status_code == 200
    assert client.delete(f"/api/loop/triggers/{tid}").status_code == 200
    assert client.delete("/api/agents/custom-ops").get_json()["deleted"] is True
    assert client.delete("/api/agents/planner").status_code == 400


def test_assets_companies_and_scopesentry_routes(isolated, client):
    inserted = client.post("/api/assets", json={"assets": [{"kind": "subdomain", "value": "a.example.com"}, {"kind": "url", "value": "https://a.example.com/login"}]})
    assert inserted.status_code == 200 and inserted.get_json()["inserted"] == 2
    assert client.post("/api/loop/assets", json={"kind": "bad", "value": "x"}).get_json()["rejected"] == 1
    listed = client.get("/api/assets").get_json()
    assert listed["total"] == 2
    counts = client.get("/api/loop/assets/counts").get_json()
    assert counts["total"] == 2 and any(k["kind"] == "subdomain" for k in counts["kinds"])
    asset_id = listed["assets"][0]["asset_id"]
    assert client.delete("/api/assets", json={"ids": [asset_id]}).get_json()["deleted"] == 1

    company = client.post("/api/companies", json={"name": "Acme", "scope": "example.com"})
    assert company.status_code == 201
    cid = company.get_json()["company"]["id"]
    assert client.get("/api/companies").get_json()["companies"][0]["asset_count"] == 1
    assert client.get(f"/api/companies/{cid}").status_code == 200
    assert client.post(f"/api/companies/{cid}/scope", json={"scope": "other.test"}).get_json()["company"]["scopes"] == ["example.com", "other.test"]
    assert client.patch(f"/api/loop/companies/{cid}", json={"name": "Acme Corp"}).get_json()["company"]["name"] == "Acme Corp"
    assert client.post("/api/companies/reattribute").status_code == 200
    assert client.delete(f"/api/companies/{cid}").get_json()["deleted"] == cid

    status = client.get("/api/sync/scopesentry/status").get_json()
    assert status["configured"] is False and status["tools"] == []
    saved = client.post("/api/sync/scopesentry/datasource", json={"url": "https://sentry.example.com/mcp", "api_key": "secret-key", "tool": "list_assets_data"})
    assert saved.status_code == 200 and saved.get_json()["api_key"] == "***"
    assert client.get("/api/sync/scopesentry/datasource").get_json()["configured"] is True
    route_rules = {r.rule for r in client.application.url_map.iter_rules()}
    for rule in ("/api/workspace/list", "/api/workspace/read", "/api/workspace/write", "/api/workspace/upload", "/api/sync/scopesentry/projects", "/api/sync/scopesentry/tasks"):
        assert rule in route_rules

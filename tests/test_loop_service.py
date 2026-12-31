"""Tests for the loop service projections and operator endpoints."""

from __future__ import annotations

import json
import types
from pathlib import Path

import pytest
from flask import Blueprint, Flask

from modules.loop import action_tools, paths, service

_REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def store_dir(tmp_path):
    with paths.store_dir_override(tmp_path):
        yield tmp_path


def _seed_task(store_dir):
    from modules.lazy_loop import ExplorationGraph, TaskStore

    store = TaskStore()
    task = store.create("prove the web path", "service projection fixture")
    store.add_scope(task.task_id, "ip", "10.0.0.5", "authorized")
    graph = ExplorationGraph(task.task_id)
    graph.add_node("goal", "confirm the SQLi", state="pending")
    graph.add_node("intent", "probe /search", state="pending", priority=70)
    graph.add_node("hint", "try a quote first", state="open")
    graph.add_node(
        "fact",
        "can read users",
        state="done",
        meta={"subtype": "capability", "status": "held", "holder": "www-data", "verb": "read", "object": "users"},
    )
    graph.add_node("finding", "SQLi in search parameter", state="done", meta={"severity": "high"})
    return store, task.task_id


def _app(monkeypatch):
    import lazyc2.blueprints.session_auth as session_auth
    from lazyc2.blueprints.loop_console import loop_console_bp

    monkeypatch.setattr(session_auth, "current_user", types.SimpleNamespace(is_authenticated=True, username="operator"))
    app = Flask(
        __name__,
        template_folder=str(_REPO_ROOT / "templates"),
        static_folder=str(_REPO_ROOT / "static"),
    )
    app.config["TESTING"] = True
    app.jinja_env.globals["current_user"] = types.SimpleNamespace(is_authenticated=True, username="operator")

    @app.route("/")
    def index():
        return "index"

    configurator = Blueprint("configurator", __name__)

    @configurator.route("/loop/skills")
    def loop_skills_page():
        return "skills"

    @configurator.route("/loop/configurator")
    def loop_configurator_page():
        return "config"

    app.register_blueprint(configurator)
    app.register_blueprint(loop_console_bp)
    return app


def test_task_plan_and_tasks_projection(store_dir):
    store, task_id = _seed_task(store_dir)
    svc = service.LoopService(store=store)
    rows = svc.tasks()
    assert rows and rows[0]["task_id"] == task_id
    assert "launch_context" in rows[0]
    plan = svc.task_plan(task_id)
    assert plan["task"]["task_id"] == task_id
    assert any("SQLi" in goal["text"] for goal in plan["goals"])
    assert plan["pending"] and plan["hints"]
    assert plan["counts"]["findings"] == 1
    assert svc.plan(task_id)["task"]["goal"] == "prove the web path"
    with pytest.raises(KeyError):
        svc.task_plan("missing")


def test_task_capabilities_projection(store_dir):
    store, task_id = _seed_task(store_dir)
    svc = service.LoopService(store=store)
    payload = svc.task_capabilities(task_id)
    assert payload["capabilities"]["held"][0]["verb"] == "read"
    assert "[Capabilities]" in payload["rendered"]
    assert svc.capabilities(task_id)["task_id"] == task_id
    with pytest.raises(KeyError):
        svc.capabilities("missing")


def test_task_web_filters_web_assets_and_reports_coverage(store_dir):
    store, task_id = _seed_task(store_dir)
    from modules.lazy_loop import AssetGraph

    assets = AssetGraph()
    assets.insert("url", "http://10.0.0.5/search", task_id=task_id)
    assets.insert("service", "10.0.0.5:80", task_id=task_id)
    assets.insert("ip", "10.0.0.5", task_id=task_id)
    svc = service.LoopService(store=store, assets=assets)
    payload = svc.task_web(task_id)
    kinds = {row["kind"] for row in payload["targets"]}
    assert kinds == {"url", "service"}
    assert payload["count"] == 2 and payload["targets"] == payload["assets"]
    assert payload["coverage"]["total"] == 2
    assert {row["kind"] for row in payload["untested"]} <= {"url", "service"}
    assert svc.web(task_id)["task_id"] == task_id
    with pytest.raises(KeyError):
        svc.task_web("missing")


def test_task_identity_lists_and_diffs(store_dir, monkeypatch):
    store, task_id = _seed_task(store_dir)
    from modules.lazy_loop import TrafficLog

    log = TrafficLog(task_id)
    log.record("http", "curl http://10.0.0.5/", "ok", meta={"exchange_id": "ex-1"})
    log.record("bash", "whoami", "root")
    svc = service.LoopService(store=store)
    payload = svc.task_identity(task_id)
    assert payload["count"] == 1
    assert payload["exchanges"][0]["template"]
    assert set(payload["exchanges"][0]) == {"digest", "ts", "kind", "template"}
    with pytest.raises(ValueError):
        svc.task_identity(task_id, baseline="abc")
    captured = {}

    def _diff(tid, base, other):
        captured["args"] = (tid, base, other)
        return {"changes": ["cookie"]}

    monkeypatch.setattr("modules.loop.identity_diff.diff_task_identity", _diff)
    diff = svc.task_identity(task_id, baseline="a" * 16, comparison="b" * 16)
    assert diff == {"changes": ["cookie"], "task_id": task_id}
    assert captured["args"] == (task_id, "a" * 16, "b" * 16)
    assert svc.identity(task_id, "a" * 16, "b" * 16)["task_id"] == task_id
    with pytest.raises(KeyError):
        svc.task_identity("missing")


def test_task_objectives_reads_task_owned_queue_rows(store_dir, monkeypatch, tmp_path):
    store, task_id = _seed_task(store_dir)
    import modules.lazy_loop as loop

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(loop, "SESSIONS_DIR", sessions)
    rows = [
        {"id": "o1", "text": "check admin", "status": "pending", "context": {"task_id": task_id}},
        {"id": "o2", "text": "other task", "status": "pending", "context": {"task_id": "t9999"}},
    ]
    (sessions / "objectives.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\nnot-json\n")
    svc = service.LoopService(store=store)
    payload = svc.task_objectives(task_id)
    assert [row["id"] for row in payload["objectives"]] == ["o1"]
    assert payload["count"] == 1 and payload["goals"]
    assert svc.objectives(task_id)["goals"] == payload["goals"]
    with pytest.raises(KeyError):
        svc.task_objectives("missing")


def test_pivots_labs_experiments_and_flags(store_dir, monkeypatch):
    svc = service.LoopService()
    monkeypatch.setattr(action_tools, "pivot_status", lambda: {"nodes": [{"ip": "10.0.0.9"}], "count": 1})
    assert svc.pivots()["count"] == 1
    monkeypatch.setattr(
        "modules.lazybox.catalogue",
        lambda: {"scenarios": [{"scenario": "ad-lab"}], "families": [], "totals": {"scenarios": 1, "families": 0}},
    )
    labs = svc.labs()
    assert labs["scenarios"][0]["scenario"] == "ad-lab"
    action_tools.record_experiment("web enum", outcome="2 paths", task_id="t1")
    action_tools.capture_flag(task_id="t1", text="HTB{loop_flag}", source="search")
    assert svc.experiments("t1")["count"] == 1
    assert svc.experiments("other")["count"] == 0
    assert svc.flags("t1")["flags"][0]["flag"] == "HTB{loop_flag}"


def test_events_returns_only_rows_after_cursor(store_dir, monkeypatch, tmp_path):
    db = tmp_path / "loop_state.db"
    monkeypatch.setenv("LAZYOWN_LOOP_DB", str(db))
    from modules.loop.event_store import EventStore

    writer = EventStore(str(db))
    first = writer.append_event({"kind": "outcome", "task_id": "t1", "title": "one"})
    second = writer.append_event({"kind": "outcome", "task_id": "t1", "title": "two"})
    writer.append_event({"kind": "outcome", "task_id": "t2", "title": "other"})
    svc = service.LoopService()
    rows = svc.events(first, task_id="t1")
    assert [row["title"] for row in rows] == ["two"]
    assert rows[0]["id"] == second and rows[0]["payload"]["title"] == "two"
    assert [row["title"] for row in svc.events(0, task_id="t1")] == ["one", "two"]


def test_loop_console_routes_and_sse_replay(store_dir, monkeypatch, tmp_path):
    store, task_id = _seed_task(store_dir)
    db = tmp_path / "loop_state.db"
    monkeypatch.setenv("LAZYOWN_LOOP_DB", str(db))
    from modules.loop.event_store import EventStore

    writer = EventStore(str(db))
    writer.append_event({"kind": "outcome", "task_id": task_id, "title": "boom"})
    monkeypatch.setattr(action_tools, "pivot_status", lambda: {"nodes": [], "chains": [], "count": 0})
    monkeypatch.setattr(
        "modules.lazybox.catalogue",
        lambda: {"scenarios": [], "families": [], "totals": {"scenarios": 0, "families": 0}},
    )
    app = _app(monkeypatch)
    routes = {rule.rule for rule in app.url_map.iter_rules()}
    for route in (
        "/loop/labs",
        "/loop/research",
        "/api/loop/task/<task_id>/plan",
        "/api/loop/task/<task_id>/capabilities",
        "/api/loop/task/<task_id>/web",
        "/api/loop/task/<task_id>/identity",
        "/api/loop/task/<task_id>/objectives",
        "/api/loop/pivots",
        "/api/loop/labs",
        "/api/loop/experiments",
        "/api/loop/flags",
        "/api/loop/stream",
    ):
        assert route in routes
    client = app.test_client()
    plan = client.get(f"/api/loop/task/{task_id}/plan")
    assert plan.status_code == 200 and plan.get_json()["task"]["task_id"] == task_id
    assert client.get("/api/loop/task/missing/plan").status_code == 404
    assert client.get(f"/api/loop/task/{task_id}/capabilities").status_code == 200
    assert client.get(f"/api/loop/task/{task_id}/web").status_code == 200
    assert client.get(f"/api/loop/task/{task_id}/objectives").status_code == 200
    assert client.get(f"/api/loop/task/{task_id}/identity").status_code == 200
    assert client.get(f"/api/loop/task/{task_id}/identity?baseline=abc").status_code == 400
    assert client.get("/api/loop/pivots").get_json()["count"] == 0
    assert client.get("/api/loop/labs").status_code == 200
    assert client.get("/api/loop/experiments").status_code == 200
    assert client.get("/api/loop/flags").status_code == 200
    app.jinja_env.get_template("loop_labs.html")
    app.jinja_env.get_template("loop_research.html")
    stream = client.get(f"/api/loop/stream?task={task_id}&once=1")
    assert stream.status_code == 200
    assert stream.mimetype == "text/event-stream"
    body = stream.get_data(as_text=True)
    assert "event: loop" in body and "boom" in body
    assert "event: done" in body
    assert client.get(f"/api/loop/stream?task={task_id}&follow=0").status_code == 200


def test_task_signals_projection_and_console_route(store_dir, monkeypatch):
    store, task_id = _seed_task(store_dir)
    from modules.lazy_loop import TrafficLog

    monkeypatch.setattr("modules.lazy_proxy.shared_recorder", lambda: None)
    TrafficLog(task_id).record(
        "http",
        "GET https://app.example.test/static/app.js.map",
        "HTTP 200 application/json sourceMappingURL=app.js.map",
        {"host": "app.example.test", "status": 200, "exchange_id": "ex-sig"},
    )
    svc = service.LoopService(store=store)
    payload = svc.task_signals(task_id)
    assert payload["task_id"] == task_id
    assert payload["count"] >= 1
    assert any(item["kind"] == "source_map" for item in payload["signals"])
    assert "Passive traffic signals" in payload["rendered"]
    with pytest.raises(KeyError):
        svc.task_signals("missing")
    client = _app(monkeypatch).test_client()
    response = client.get(f"/api/loop/task/{task_id}/signals")
    assert response.status_code == 200
    assert response.get_json()["count"] >= 1
    missing = client.get("/api/loop/task/missing/signals")
    assert missing.status_code == 404


def test_task_chains_projection_and_console_route(store_dir):
    store, task_id = _seed_task(store_dir)
    from modules.lazy_loop import ExplorationGraph

    graph = ExplorationGraph(task_id)
    graph.add_node("finding", "SQLi in login", state="done", meta={"vulnclass": "sqli", "host": "10.0.0.5"})
    svc = service.LoopService(store=store)
    payload = svc.task_chains(task_id)
    assert payload["count"] >= 1
    assert any(row["rule_id"] == "sqli_to_auth_or_exec" for row in payload["chains"])
    assert "Unlocked chains" in payload["rendered"]
    with pytest.raises(KeyError):
        svc.task_chains("missing")


def test_apt_distil_scan_gym_epochs_and_findings_routes(store_dir, monkeypatch, tmp_path):
    store, task_id = _seed_task(store_dir)
    monkeypatch.setattr("modules.apt_distil.epochs.EPOCHS_DIR", tmp_path / "epochs")
    from modules import redteam_gym
    from modules.lazy_loop import ActivityLog, ExplorationGraph, FindingService
    from modules.loop import finding_verification, task_brief

    graph = ExplorationGraph(task_id)
    FindingService(task_id, graph, ActivityLog(task_id), store).report(
        "SQLi in search",
        summary="query result user=alice",
        poc="query result user=alice",
        severity="high",
        poe_level=3,
        evidence_quotes=["query result user=alice"],
    )
    svc = service.LoopService(store=store)
    apt = svc.task_apt_distil(task_id)
    assert apt["task_id"] == task_id
    assert "summary" in apt and "block" in apt and "epochs" in apt
    view = svc.task_findings_view(task_id)
    row = next(item for item in view["findings"] if item["poe_level"] == 3)
    assert row["poe_level"] == 3
    assert row["verification"] == finding_verification.VERIFIED
    assert row["evidence_quotes"] == ["query result user=alice"]
    brief = task_brief.build(task_id, graph)
    assert any(row.get("poe_level") == 3 for row in brief["last_findings"])
    assert "observation_blindspots" in brief and "apt_experience" in brief

    app = _app(monkeypatch)
    client = app.test_client()
    response = client.get(f"/api/loop/task/{task_id}/apt-distil")
    assert response.status_code == 200 and response.get_json()["task_id"] == task_id
    assert client.get("/api/loop/apt-distil?task=missing").status_code == 404
    assert client.get("/api/loop/apt-distil").status_code == 200

    nmap = (        "<?xml version='1.0'?><nmaprun><host><ports><port protocol='tcp' portid='22'>"
        "<state state='open'/><service name='ssh' product='OpenSSH' version='8.9'/></port>"
        "</ports></host></nmaprun>"
    )
    scan = client.post(
        "/api/loop/apt-distil/scan",
        json={"format": "nmap", "text": nmap, "target": "10.0.0.5", "task": task_id},
    )
    assert scan.status_code == 200
    body = scan.get_json()
    assert body["format"] == "nmap" and body["assets"] == 1 and body["applied"]["assets"] == 1
    assert client.post("/api/loop/apt-distil/scan", json={"text": ""}).status_code == 400

    definitions = redteam_gym.reload_challenge_definitions()
    monkeypatch.setattr(redteam_gym, "reload_challenge_definitions", lambda: {"demo": {
        "id": "demo", "name": "Demo", "scenario": "lab", "chain": "", "objective": "test"
    }})
    assert definitions
    gyms = client.get("/api/loop/gyms")
    assert gyms.status_code == 200 and gyms.get_json()["gyms"][0]["id"] == "demo"
    dry = client.post("/api/loop/gyms/epochs", json={"gym_id": "demo", "count": 1, "dry_run": True})
    assert dry.status_code == 200 and dry.get_json()["report"]["gym_id"] == "demo"
    assert dry.get_json()["report"]["epochs"] == 1
    live = client.post("/api/loop/gyms/epochs", json={"gym_id": "demo", "dry_run": False})
    assert live.status_code == 400


def test_loop_catalog_exposes_enabled_iis_verbs_and_addons(store_dir, monkeypatch):
    from modules import auto_registry, verb_catalog
    from modules.loop import skills

    entries = verb_catalog.entries()
    for name in (
        "iis_webdav_upload_asp",
        "nemesiis_check",
        "nemesiis_poc",
        "addon:nemesiis_check",
        "addon:nemesiis_poc",
        "lazy_addon",
    ):
        assert entries[name]["enabled"] is True, name
    assert {"iis_webdav_upload_asp", "nemesiis_check", "nemesiis_poc"} <= set(skills.get_skill("web").commands)
    hits = {name for name, _source in auto_registry.addon_hits_for("http", limit=50)}
    assert {"nemesiis_check", "nemesiis_poc"} <= hits
    assert "lazy addon nemesiis_check" in auto_registry.propose_addon_intents(["http"], target="", limit=20)
    assert auto_registry.steps_for("lazy addon nemesiis_check", "10.0.0.5") == [
        "lazy_addon run nemesiis_check --target 10.0.0.5"
    ]

    client = _app(monkeypatch).test_client()
    response = client.get("/api/loop/catalog")
    assert response.status_code == 200
    names = {row["name"] for row in response.get_json()["verbs"]}
    assert {
        "iis_webdav_upload_asp",
        "nemesiis_check",
        "nemesiis_poc",
        "addon:nemesiis_check",
        "addon:nemesiis_poc",
    } <= names
    template = (_REPO_ROOT / "templates" / "loop_catalog.html").read_text(encoding="utf-8")
    assert 'id="lz-verbs"' in template

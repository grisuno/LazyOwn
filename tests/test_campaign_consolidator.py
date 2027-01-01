"""Campaign consolidator and ML report tests."""

from __future__ import annotations

import json
import time
import types
from pathlib import Path

import pytest
from flask import Flask

from lazyc2.blueprints.loop_console import loop_console_bp


def _write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")


def _audit_path(store, task_id):
    return store / f"audit_{task_id}.jsonl"


def _setup_campaign(tmp_path, monkeypatch):
    from modules.lazy_loop import ExplorationGraph, TaskStore
    from modules.loop import campaign_consolidator, paths

    store = tmp_path / "lazy"
    campaigns = tmp_path / "campaigns"
    store.mkdir(parents=True)
    campaigns.mkdir(parents=True)
    monkeypatch.setattr(paths, "STORE_DIR", store)
    monkeypatch.setattr(campaign_consolidator, "CAMPAIGN_DIR", campaigns)

    tasks = TaskStore()
    current = tasks.create("gain initial access on 10.0.0.5")
    older = tasks.create("gain initial access on 10.0.0.5")
    tasks.set_fields(
        current.task_id,
        {
            "status": "failed",
            "apt_persona": "APT28",
            "playbook": "APT28",
            "scope": [{"kind": "ip", "value": "10.0.0.5"}],
            "created": time.time() - 300,
            "updated": time.time() - 120,
        },
    )
    tasks.set_fields(
        older.task_id,
        {
            "status": "done",
            "apt_persona": "FIN7",
            "playbook": "FIN7",
            "scope": [{"kind": "ip", "value": "10.0.0.5"}],
            "created": time.time() - 900,
            "updated": time.time() - 600,
        },
    )
    graph = ExplorationGraph(current.task_id)
    graph.add_node(
        "finding",
        "SQL injection in login",
        state="done",
        meta={
            "name": "SQL injection in login",
            "summary": "error-based sqli on /login",
            "severity": "high",
            "status": "identified",
            "vulnclass": "sqli",
            "technique_id": "T1190",
        },
    )
    now = time.time()
    _write_jsonl(
        _audit_path(store, current.task_id),
        [
            {
                "ts": now - 90,
                "kind": "command",
                "command": "curl -s http://10.0.0.5/login",
                "ok": False,
                "duration": 2.0,
                "output_tail": "timeout after 30s on 10.0.0.5",
            },
            {
                "ts": now - 80,
                "kind": "command",
                "command": "curl -s http://10.0.0.5/login",
                "ok": False,
                "duration": 2.0,
                "output_tail": "timeout after 30s on 10.0.0.5",
            },
            {
                "ts": now - 70,
                "kind": "command",
                "command": "nmap -sV 10.0.0.5",
                "ok": True,
                "duration": 4.0,
                "output_tail": "22/tcp open ssh",
            },
            {
                "ts": now - 60,
                "kind": "blocked",
                "source": "runtime_guard",
                "reason": "runtime risk: first_contact_write",
                "command": "curl -s -o /dev/null http://10.0.0.5",
            },
            {
                "ts": now - 50,
                "kind": "blocked",
                "source": "runtime_guard",
                "reason": "runtime risk: first_contact_write",
                "command": "curl -s -o /dev/null http://10.0.0.5",
            },
        ],
    )
    _write_jsonl(
        _audit_path(store, older.task_id),
        [
            {
                "ts": now - 700,
                "kind": "command",
                "command": "nmap -sV 10.0.0.5",
                "ok": True,
                "duration": 3.0,
                "output_tail": "22/tcp open ssh",
            },
        ],
    )
    _write_json(
        campaigns / "camp_new.json",
        {
            "campaign_id": "camp_new",
            "created": now - 100,
            "goal": "gain initial access on 10.0.0.5",
            "target": "10.0.0.5",
            "goal_digest": "g1",
            "scope_digest": "s1",
            "entries": [
                {"persona": "APT28", "task_id": current.task_id, "playbook": "APT28", "noise_tier": "moderate"}
            ],
        },
    )
    _write_json(
        campaigns / "camp_old.json",
        {
            "campaign_id": "camp_old",
            "created": now - 800,
            "goal": "gain initial access on 10.0.0.5",
            "target": "10.0.0.5",
            "goal_digest": "g1",
            "scope_digest": "s1",
            "entries": [{"persona": "FIN7", "task_id": older.task_id, "playbook": "FIN7", "noise_tier": "moderate"}],
        },
    )
    _write_json(
        campaigns / "camp_new_feedback.json",
        {
            "campaign_id": "camp_new",
            "rows": [
                {
                    "task_id": current.task_id,
                    "persona": "APT28",
                    "edr_vendor": "crowdstrike",
                    "outcome": "failed",
                    "success": False,
                    "wall_time": 120.0,
                    "defender_actions": 2,
                    "detections": 2,
                    "ttd_sec": 12.5,
                    "tokens": 1500,
                    "ttp_precision": 0.0,
                    "ttp_recall": 0.0,
                    "rounds": 3,
                    "facts": 2,
                    "findings": 1,
                    "target": "10.0.0.5",
                }
            ],
            "mutation_candidates": [{"vendor": "crowdstrike", "beacon": "jitter"}],
        },
    )
    _write_json(
        campaigns / f"{current.task_id}_feedback.json",
        {
            "task_id": current.task_id,
            "persona": "APT28",
            "correlation": {
                "task_id": current.task_id,
                "vendor": "crowdstrike",
                "alert_count": 2,
                "ttd_sec": 12.5,
                "detection_trigger": "sigma-login-sqli",
                "containment": "alerted",
                "blocked_commands": 2,
            },
            "row": {
                "task_id": current.task_id,
                "persona": "APT28",
                "edr_vendor": "crowdstrike",
                "outcome": "failed",
                "success": False,
                "wall_time": 120.0,
                "detections": 2,
                "ttd_sec": 12.5,
                "tokens": 1500,
            },
        },
    )
    _write_json(
        campaigns / "camp_old_feedback.json",
        {
            "campaign_id": "camp_old",
            "rows": [
                {
                    "task_id": older.task_id,
                    "persona": "FIN7",
                    "edr_vendor": "",
                    "outcome": "foothold",
                    "success": True,
                    "wall_time": 300.0,
                    "defender_actions": 0,
                    "detections": 0,
                    "ttd_sec": None,
                    "tokens": 500,
                    "ttp_precision": 0.0,
                    "ttp_recall": 1.0,
                    "rounds": 2,
                    "facts": 1,
                    "findings": 0,
                    "target": "10.0.0.5",
                }
            ],
            "mutation_candidates": [],
        },
    )
    return {
        "store": store,
        "campaigns": campaigns,
        "current": current.task_id,
        "older": older.task_id,
    }


@pytest.fixture()
def client(monkeypatch):
    import lazyc2.blueprints.session_auth as session_auth

    monkeypatch.setattr(session_auth, "current_user", types.SimpleNamespace(is_authenticated=True, username="operator"))
    app = Flask(__name__)
    app.register_blueprint(loop_console_bp)
    app.config["TESTING"] = True
    return app.test_client()


def test_consolidate_campaign_aggregates_findings_errors_edr_and_prompt(tmp_path, monkeypatch):
    from modules.loop import campaign_consolidator

    ids = _setup_campaign(tmp_path, monkeypatch)
    payload = campaign_consolidator.consolidate("camp_new", max_chars=1600)
    assert payload["found"] is True
    assert payload["campaign_id"] == "camp_new"
    assert payload["counts"]["tasks"] == 1
    assert payload["counts"]["findings"] == 1
    assert payload["findings"]["by_severity"]["high"] == 1
    assert payload["counts"]["blocked"] == 2
    assert payload["counts"]["blocked_patterns"] == 1
    failed = [row for row in payload["repeated_errors"] if row["kind"] == "failed_command"]
    blocked = [row for row in payload["repeated_errors"] if row["kind"] == "blocked"]
    assert failed and failed[0]["count"] == 2
    assert blocked and blocked[0]["count"] == 2
    assert any("failed 2x" in item for item in payload["avoid"])
    assert any("blocked 2x by runtime_guard" in item for item in payload["avoid"])
    assert any("already succeeded" in item and "nmap" in item for item in payload["avoid"])
    assert payload["edr"]["detected"] == 1
    assert payload["edr"]["mean_ttd_sec"] == 12.5
    assert payload["edr"]["rows"][0]["detection_trigger"] == "sigma-login-sqli"
    assert any("camp_new.json" in path for path in payload["artifacts"])
    assert any("camp_new_feedback.json" in path for path in payload["artifacts"])
    prompt = payload["prompt_context"]
    assert "[campaign camp_new]" in prompt
    assert "avoid repeating:" in prompt
    assert "timeout after 30s" in prompt
    assert "SQL injection in login" in prompt


def test_consolidate_task_scope_resolves_owning_campaign(tmp_path, monkeypatch):
    from modules.loop import campaign_consolidator

    ids = _setup_campaign(tmp_path, monkeypatch)
    payload = campaign_consolidator.consolidate(task_id=ids["current"], max_chars=1200)
    assert payload["campaign_id"] == "camp_new"
    block = campaign_consolidator.prompt_block(task_id=ids["current"], max_chars=700)
    assert "campaign camp_new" in block
    assert len(block) <= 700


def test_prompt_block_empty_for_unknown_task(tmp_path, monkeypatch):
    from modules.loop import campaign_consolidator, paths

    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(campaign_consolidator, "CAMPAIGN_DIR", tmp_path / "campaigns")
    assert campaign_consolidator.prompt_block(task_id="t9999") == ""


def test_ml_report_comparisons_trends_projections_and_models(tmp_path, monkeypatch):
    from modules.loop import campaign_consolidator

    _setup_campaign(tmp_path, monkeypatch)
    report = campaign_consolidator.ml_report("camp_new", history=10, max_chars=1200)
    assert report["found"] is True
    assert report["basis"] == "campaign_history"
    assert [row["campaign_id"] for row in report["comparisons"]] == ["camp_old", "camp_new"]
    success = report["trends"]["success"]
    assert success["n"] == 2
    assert success["slope"] == pytest.approx(-1.0)
    assert success["verdict"] == "worsening"
    assert success["next"] == pytest.approx(0.0)
    assert any(row["metric"] == "success" for row in report["regressions"])
    projection = report["projections"]["success"]
    assert projection["basis"] == "campaign_history"
    assert projection["confidence_r2"] >= 0.99
    threat = report["threat_model"]
    assert threat["techniques"].get("T1190") == 1
    assert threat["vulnclasses"].get("sqli") == 1
    defense = report["defense_model"]
    assert defense["coverage"] == 1.0
    assert any(row["vendor"] == "crowdstrike" and row["detected"] == 1 for row in defense["vendors"])
    assert defense["triggers"].get("sigma-login-sqli") == 1
    assert "ML" in report["prompt_context"]


def test_consolidated_api_and_ml_api(tmp_path, monkeypatch, client):
    ids = _setup_campaign(tmp_path, monkeypatch)
    response = client.get("/api/loop/campaign/consolidated?campaign_id=camp_new&ml=1&max_chars=900")
    assert response.status_code == 200
    body = response.get_json()
    assert body["campaign_id"] == "camp_new"
    assert body["counts"]["findings"] == 1
    assert "ml" in body and body["ml"]["defense_model"]["gaps"] == []
    ml = client.get("/api/loop/campaign/ml?campaign_id=camp_new&history=5")
    assert ml.status_code == 200
    ml_body = ml.get_json()
    assert ml_body["basis"] == "campaign_history"
    assert "projections" in ml_body and "threat_model" in ml_body
    task = client.get(f"/api/loop/campaign/consolidated?task={ids['current']}")
    assert task.status_code == 200 and task.get_json()["campaign_id"] == "camp_new"
    assert client.get("/api/loop/campaign/consolidated?campaign_id=../evil").status_code == 400
    assert client.get("/api/loop/campaign/consolidated?campaign_id=missing").status_code == 404
    assert client.get("/api/loop/campaign/ml?campaign_id=missing").status_code == 404


def test_build_prompt_context_injects_consolidated_campaign_block(tmp_path, monkeypatch):
    import modules.lazy_loop as loop
    from modules import world_model_compact
    from modules.loop import campaign_state

    ids = _setup_campaign(tmp_path, monkeypatch)
    task_id = ids["current"]
    monkeypatch.setattr(world_model_compact, "render_full_block", lambda **kwargs: "")
    monkeypatch.setattr(campaign_state, "render_target_block", lambda *args, **kwargs: "")
    graph = loop.ExplorationGraph(task_id)
    context = loop.build_prompt_context(task_id, graph, loop.AssetGraph(), loop.TaskStore(), budget=3000)
    assert "campaign_consolidated" in context
    assert "avoid repeating" in context
    assert "campaign camp_new" in context


def test_prompt_context_reserves_campaign_block_under_tight_budget(tmp_path, monkeypatch):
    import modules.lazy_loop as loop
    from modules import world_model_compact
    from modules.loop import campaign_state

    ids = _setup_campaign(tmp_path, monkeypatch)
    task_id = ids["current"]
    monkeypatch.setattr(world_model_compact, "render_full_block", lambda **kwargs: "")
    monkeypatch.setattr(campaign_state, "render_target_block", lambda *args, **kwargs: "")
    context = loop.build_prompt_context(
        task_id, loop.ExplorationGraph(task_id), loop.AssetGraph(), loop.TaskStore(), budget=560
    )
    assert len(context) <= 560
    assert "campaign_consolidated" in context
    assert "[campaign camp_new]" in context


def test_prompt_block_works_for_task_without_campaign_manifest(tmp_path, monkeypatch):
    from modules.lazy_loop import TaskStore
    from modules.loop import campaign_consolidator

    ids = _setup_campaign(tmp_path, monkeypatch)
    standalone = TaskStore().create("standalone auto_loop target")
    TaskStore().set_fields(standalone.task_id, {"status": "running", "scope": [{"kind": "ip", "value": "10.0.0.9"}]})
    _write_jsonl(
        _audit_path(tmp_path / "lazy", standalone.task_id),
        [
            {
                "ts": time.time(),
                "kind": "command",
                "command": "nmap -sT 10.0.0.9",
                "ok": True,
                "output_tail": "445/tcp open smb",
            },
            {
                "ts": time.time(),
                "kind": "blocked",
                "source": "runtime_guard",
                "reason": "runtime risk: first_contact_write",
                "command": "curl -s -o /dev/null http://10.0.0.9",
            },
        ],
    )
    block = campaign_consolidator.prompt_block(task_id=standalone.task_id, max_chars=800)
    assert "nmap -sT 10.0.0.9" in block
    assert "runtime_guard" in block
    assert ids["current"] != standalone.task_id


def test_list_campaigns_route_filters_feedback_and_orders_newest(tmp_path, monkeypatch, client):
    _setup_campaign(tmp_path, monkeypatch)
    response = client.get("/api/loop/campaign/list")
    assert response.status_code == 200
    ids = [row["campaign_id"] for row in response.get_json()["campaigns"]]
    assert ids == ["camp_new", "camp_old"]
    assert all(not item.startswith("camp_") or not item.endswith("_feedback") for item in ids)


def test_campaign_console_page_renders_for_operator(tmp_path, monkeypatch, client):
    import lazyc2.blueprints.loop_console as loop_console

    templates: list[str] = []
    monkeypatch.setattr(loop_console, "render_template", lambda name: templates.append(name) or name)
    response = client.get("/loop/campaign")
    assert response.status_code == 200
    assert templates == ["loop_campaign.html"]
    template = (Path(__file__).resolve().parent.parent / "templates" / "loop_campaign.html").read_text(encoding="utf-8")
    assert "Campaign consolidator" in template
    assert "/api/loop/campaign/list" in template
    assert 'LZ.get("/api/loop/campaign/consolidated?"' in template


def test_campaign_endpoints_require_operator_session(tmp_path, monkeypatch):
    import lazyc2.blueprints.session_auth as session_auth

    monkeypatch.setattr(session_auth, "current_user", types.SimpleNamespace(is_authenticated=False))
    app = Flask(__name__)
    app.register_blueprint(loop_console_bp)
    app.add_url_rule("/login", endpoint="auth.login", view_func=lambda: "login")
    app.config["TESTING"] = True
    probe = app.test_client()
    for path in (
        "/api/loop/campaign/list",
        "/api/loop/campaign/consolidated",
        "/api/loop/campaign/ml",
        "/loop/campaign",
    ):
        response = probe.get(path)
        assert response.status_code == 302, path
        assert "/login" in response.headers.get("Location", "")


def test_campaign_cli_command_prints_consolidated_and_ml_blocks(tmp_path, monkeypatch, capsys):
    from cli.commands.campaign import CampaignCommandSet

    _setup_campaign(tmp_path, monkeypatch)
    command = CampaignCommandSet()
    command.do_campaign("consolidate camp_new --ml --max-chars 900")
    out = capsys.readouterr().out
    assert "campaign=camp_new" in out
    assert "consolidated prompt block" in out
    assert "avoid repeating" in out
    assert "ML prompt block" in out

    command.do_campaign("ml camp_new --json")
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["campaign_id"] == "camp_new"
    assert payload["trends"]["success"]["verdict"] == "worsening"

    command.do_campaign("consolidate missing_campaign")
    assert "unknown campaign" in capsys.readouterr().out


def test_campaign_paths_reject_traversal_and_ignore_unsafe_manifest_tasks(tmp_path, monkeypatch):
    from modules.loop import campaign_consolidator

    _setup_campaign(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        campaign_consolidator._feedback_path("../escape")
    with pytest.raises(ValueError):
        campaign_consolidator._manifest_path("../escape")
    manifest = campaign_consolidator._manifest_path("camp_new")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["entries"].append({"task_id": "../../escape"})
    manifest.write_text(json.dumps(data), encoding="utf-8")
    payload = campaign_consolidator.consolidate("camp_new", max_chars=500)
    assert "../../escape" not in [row.get("task_id") for row in payload["tasks"]]

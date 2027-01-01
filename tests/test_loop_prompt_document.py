"""Prompt bodies live in YAML, overrides are versioned and correlated with outcomes."""

from __future__ import annotations

import json

import pytest

from modules.loop import loop_prompts, paths, prompt_doc


@pytest.fixture()
def isolated_prompt_store(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    prompt_doc.reset_cache()
    yield tmp_path
    prompt_doc.reset_cache()


def test_document_is_the_default_source_and_covers_catalog(isolated_prompt_store, tmp_path, monkeypatch):
    assert prompt_doc.document_version() >= 1
    assert prompt_doc.document_fingerprint()
    ids = {entry["id"] for entry in loop_prompts.catalog()}
    assert {"goals", "planner", "worker", "planner_oneshot", "worker_agentic_rules", "role:sage"} <= ids
    assert "blindspot_review" in ids and "noa_handoff_summary" in ids

    doc = tmp_path / "prompts.yaml"
    doc.write_text(
        "version: 7\nprompts:\n  worker_agentic_rules:\n    label: x\n    kind: system\n    lane: worker\n    group: worker\n    description: d\n    body: 'YAML RULES ONLY'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LAZYOWN_PROMPT_DOCUMENT", str(doc))
    prompt_doc.reset_cache()
    assert prompt_doc.document_version() == 7
    assert loop_prompts.default("worker_agentic_rules") == "YAML RULES ONLY"
    assert loop_prompts.effective("worker_agentic_rules").startswith("YAML RULES ONLY")
    assert "BOUNDARY RULE" in loop_prompts.effective("worker_agentic_rules")


def test_override_versions_restore_and_active_manifest(isolated_prompt_store):
    first = loop_prompts.set_override("finding_triage", "TRIAGE {{Severity}} {{Class}} {{Summary}} {{Existing}}", note="v1")
    second = loop_prompts.set_override("finding_triage", "TRIAGE2 {{Severity}} {{Class}} {{Summary}} {{Existing}}", note="v2")
    assert first["version"] == 1 and second["version"] == 2
    rows = loop_prompts.versions("finding_triage")
    assert [row["version"] for row in rows] == [2, 1]
    assert rows[0]["note"] == "v2" and rows[0]["sha256"]
    assert loop_prompts.effective("finding_triage", {"Severity": "high", "Class": "x", "Summary": "s", "Existing": ""}).startswith("TRIAGE2")

    restored = loop_prompts.restore_version("finding_triage", 1)
    assert restored["version"] == 3
    assert loop_prompts.effective("finding_triage", {"Severity": "high", "Class": "x", "Summary": "s", "Existing": ""}).startswith("TRIAGE ")
    manifest = loop_prompts.active_manifest()
    assert manifest["document_version"] >= 1
    assert manifest["overrides"]["finding_triage"]["version"] == 3
    assert manifest["overrides"]["finding_triage"]["sha256"]

    wrap = loop_prompts.set_override("wrapup:worker:per_run", "WRAP BODY", note="wrap")
    assert wrap["version"] == 1
    with pytest.raises(ValueError):
        loop_prompts.restore_version("finding_triage", 999)


def test_task_outcome_carries_prompt_manifest(isolated_prompt_store, tmp_path, monkeypatch):
    from modules.loop import paths as loop_paths
    from modules.loop import task_outcome

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    loop_prompts.set_override("judge_command", "JUDGE CUSTOM", note="exp")
    outcome = task_outcome.build("t1")
    assert outcome["prompts"]["overrides"]["judge_command"]["version"] == 1
    assert outcome["prompts"]["document_version"] >= 1
    json.dumps(outcome)


def test_flask_prompt_catalog_versions_and_restore(isolated_prompt_store, monkeypatch):
    import types

    from flask import Flask

    from lazyc2.blueprints import session_auth
    from lazyc2.blueprints.loop_console import loop_console_bp

    monkeypatch.setattr(session_auth, "current_user", types.SimpleNamespace(is_authenticated=True, username="operator"))
    from pathlib import Path

    app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / "templates"))
    app.register_blueprint(loop_console_bp)
    app.jinja_env.globals["current_user"] = types.SimpleNamespace(is_authenticated=True, username="operator")

    @app.route("/")
    def index():
        return "ok"

    app.config["TESTING"] = True
    from lazyc2.security.csrf import CSRFPolicy

    app.config["LAZYOWN_CSRF_POLICY"] = CSRFPolicy()
    app.config["LAZYOWN_CSRF_ENABLED_FN"] = lambda: False
    client = app.test_client()
    rules = {rule.rule for rule in app.url_map.iter_rules()}
    assert "/loop/prompts" in rules
    assert (Path(__file__).resolve().parents[1] / "templates" / "loop_prompts.html").is_file()
    catalog = client.get("/api/loop/prompts")
    assert catalog.status_code == 200
    body = catalog.get_json()
    assert body["document"]["format"] == "yaml"
    assert any(e["id"] == "worker_agentic_rules" for e in body["catalog"])

    saved = client.post(
        "/api/loop/prompts",
        json={"prompt_id": "judge_command", "text": "FLASK JUDGE", "source": "pytest", "note": "n1"},
    )
    assert saved.status_code == 200 and saved.get_json()["version"] == 1
    histories = client.get("/api/loop/prompts/versions?prompt_id=judge_command")
    assert histories.status_code == 200
    rows = histories.get_json()["versions"]
    assert rows[0]["note"] == "n1"
    restored = client.post(
        "/api/loop/prompts",
        json={"prompt_id": "judge_command", "action": "restore", "version": 1},
    )
    assert restored.status_code == 200
    assert loop_prompts.override("judge_command") == "FLASK JUDGE"

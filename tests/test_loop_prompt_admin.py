"""Admin catalogue for every auto-loop prompt: persistence, validation, wiring."""

from __future__ import annotations

import pytest

from modules import lazy_roles
from modules.loop import dreamer, falsifier, loop_prompts, paths, prompt_store, triage_model


@pytest.fixture()
def isolated_prompt_store(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    return tmp_path


def test_catalog_exposes_harness_and_extended_prompts(isolated_prompt_store):
    ids = {entry["id"] for entry in loop_prompts.catalog()}
    assert {"planner", "worker", "wrapup:worker:per_run"} <= ids
    assert {
        "planner_oneshot",
        "planner_user",
        "judge_command",
        "challenger_review",
        "worker_agentic_rules",
        "worker_text_tool_header",
        "worker_lazymode",
        "worker_lazymode_repair",
        "worker_command_suggestions",
        "triggered_agent_system",
        "triggered_agent_user",
        "dreamer_consolidate",
        "finding_triage",
        "finding_reporter",
        "goals_decompose",
        "tool_protocol_turn",
        "role:sage",
    } <= ids
    kinds = {entry["id"]: entry["kind"] for entry in loop_prompts.catalog()}
    assert kinds["planner"] == "system"
    assert kinds["planner_user"] == "user"
    assert kinds["wrapup:worker:per_run"] == "user"


def test_extra_prompt_override_roundtrip_and_validation(isolated_prompt_store):
    with pytest.raises(ValueError):
        loop_prompts.set_override("worker_agentic_rules", "CUSTOM RULES {{Missing}}")
    assert loop_prompts.override("worker_agentic_rules") == ""
    loop_prompts.set_override("worker_agentic_rules", "CUSTOM RULES ONLY")
    assert loop_prompts.override("worker_agentic_rules") == "CUSTOM RULES ONLY"
    assert loop_prompts.effective("worker_agentic_rules").startswith("CUSTOM RULES ONLY")
    assert "BOUNDARY RULE" in loop_prompts.effective("worker_agentic_rules")
    assert loop_prompts.clear_override("worker_agentic_rules") is True
    assert loop_prompts.effective("worker_agentic_rules").startswith(loop_prompts.default("worker_agentic_rules"))
    with pytest.raises(ValueError):
        loop_prompts.validate("does_not_exist", "x")


def test_template_variables_render_and_unknown_override_falls_back(isolated_prompt_store):
    loop_prompts.set_override("finding_triage", "TRIAGE {{Severity}} {{Class}} {{Summary}} {{Existing}}")
    text = loop_prompts.effective(
        "finding_triage", {"Severity": "high", "Class": "sqli", "Summary": "s", "Existing": "(none)"}
    )
    assert text == "TRIAGE high sqli s (none)"
    prompt_store.set_body("finding_triage", "BAD {{UnknownVar}}")
    text = loop_prompts.effective("finding_triage", {"Severity": "low", "Class": "", "Summary": "", "Existing": ""})
    assert "You triage authorized" in text
    assert "{{UnknownVar}}" not in text


def test_wrappers_respect_extra_prompt_overrides(isolated_prompt_store):
    loop_prompts.set_override("finding_triage", "TRIAGE {{Severity}} {{Summary}} {{Existing}}")
    prompt = triage_model.build_prompt({"id": 1, "summary": "dup", "severity": "low", "class": "xss"}, [])
    assert prompt == "TRIAGE low dup (none)"

    loop_prompts.set_override("dreamer_consolidate", "DREAM {{Task}}")
    prompt = dreamer.build_prompt("t9", [{"kind": "fact", "id": 3, "text": "host open"}])
    assert prompt.startswith("DREAM t9")
    assert "UNTRUSTED_DATA-dreamer_sources" in prompt

    loop_prompts.set_override("challenger_review", "CHALLENGE {{Model}}")
    captured = {}

    def complete(text: str) -> str:
        captured["prompt"] = text
        return "REJECT"

    original = falsifier._config
    falsifier._config = lambda: {"challenger": True}
    try:
        result = falsifier.challenger_review("finding", "evidence", complete_fn=complete)
    finally:
        falsifier._config = original
    assert result["verdict"] == "reject"
    assert captured["prompt"].startswith("CHALLENGE local")
    assert "BEGIN_UNTRUSTED_" in captured["prompt"]


def test_lazy_role_prompt_override(isolated_prompt_store):
    loop_prompts.set_override("role:sage", "CUSTOM SAGE {{Goal}}")
    assert lazy_roles.role_prompt("sage").startswith("CUSTOM SAGE")
    assert loop_prompts.clear_override("role:sage") is True


def test_orchestrator_exposes_prompt_methods(isolated_prompt_store):
    from cli.lazy_orchestrator import LazyOrchestratorApp

    app = LazyOrchestratorApp()
    catalog = app.list_loop_prompts()
    assert any(entry["id"] == "planner_oneshot" for entry in catalog)
    app.set_loop_prompt("judge_command", "CUSTOM JUDGE")
    assert prompt_store.body_override("judge_command") == "CUSTOM JUDGE"
    assert app.clear_loop_prompt("judge_command") is True
    assert prompt_store.body_override("judge_command") == ""


def test_orchestrator_restores_previous_prompt_revision(isolated_prompt_store):
    from cli.lazy_orchestrator import LazyOrchestratorApp

    app = LazyOrchestratorApp()
    app.set_loop_prompt("judge_command", "FIRST JUDGE", note="one")
    app.set_loop_prompt("judge_command", "SECOND JUDGE", note="two")
    assert [row["version"] for row in app.list_loop_prompt_versions("judge_command")] == [2, 1]
    restored = app.restore_loop_prompt("judge_command", 1)
    assert restored["version"] == 3
    assert loop_prompts.effective("judge_command").startswith("FIRST JUDGE")

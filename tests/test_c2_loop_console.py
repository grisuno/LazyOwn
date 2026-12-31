"""Loop Console surfaces: routes, engine mode and prompt overrides."""

from __future__ import annotations

import pytest
from flask import Flask

from lazyc2.blueprints.loop_api import loop_api_bp
from lazyc2.blueprints.loop_console import _archive_path, loop_console_bp


def _app() -> Flask:
    """Build a bare Flask app mounting the loop blueprints."""
    app = Flask(__name__)
    app.register_blueprint(loop_api_bp)
    app.register_blueprint(loop_console_bp)
    return app


def test_loop_console_pages_are_mounted():
    rules = {rule.rule for rule in _app().url_map.iter_rules()}
    for page in (
        "/loop",
        "/loop/campaign",
        "/loop/task/<task_id>",
        "/loop/findings",
        "/loop/traffic",
        "/loop/assets",
        "/loop/agents",
        "/loop/prompts",
        "/loop/llm",
        "/loop/intercept",
        "/loop/chat",
        "/loop/catalog",
    ):
        assert page in rules


def test_loop_console_api_routes_are_mounted():
    rules = {rule.rule for rule in _app().url_map.iter_rules()}
    for route in (
        "/api/loop/console/overview",
        "/api/loop/campaign/list",
        "/api/loop/campaign/consolidated",
        "/api/loop/campaign/ml",
        "/api/loop/config",
        "/api/loop/task/<task_id>/overview",
        "/api/loop/task/<task_id>/graph",
        "/api/loop/task/<task_id>/coverage",
        "/api/loop/task/<task_id>/traffic",
        "/api/loop/task/<task_id>/traffic/<digest>",
        "/api/loop/task/<task_id>/findings/<int:finding_id>",
        "/api/loop/task/<task_id>/findings/<int:finding_id>/retest",
        "/api/loop/side",
        "/api/loop/chat",
        "/api/loop/prompts",
        "/api/loop/prompts/versions",
        "/api/loop/affinity",
        "/api/loop/intercept",
        "/api/loop/intercept/rules",
        "/api/loop/intercept/decide",
        "/api/loop/llm/health",
        "/api/loop/llm/retry",
        "/api/loop/catalog",
        "/api/loop/archives",
        "/api/loop/archives/restore",
        "/api/loop/templates",
        "/api/loop/categories",
        "/api/loop/companies",
        "/api/llm/context/summary",
        "/api/tasks/<task_id>/brief",
        "/api/tasks/<task_id>/hypotheses",
        "/api/tasks/<task_id>/capabilities",
        "/api/tasks/<task_id>/frontier",
        "/api/tasks/<task_id>/dreamer",
        "/api/tasks/<task_id>/dreamer/run",
        "/api/tasks/<task_id>/dreamer/approve",
        "/api/tasks/<task_id>/dreamer/reject",
        "/api/tasks/<task_id>/turbo",
    ):
        assert route in rules


def test_archive_path_rejects_outside_store(tmp_path, monkeypatch):
    import modules.loop.paths as paths

    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    outside = tmp_path.parent / "archive_evil.json"
    with pytest.raises(ValueError):
        _archive_path(str(outside))


def test_archive_path_accepts_inside_store(tmp_path, monkeypatch):
    import modules.loop.paths as paths

    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    inside = tmp_path / "archive_t0001_1.json"
    inside.write_text("{}")
    assert _archive_path(str(inside)) == inside.resolve()


def test_prompt_override_roundtrip(tmp_path, monkeypatch):
    import modules.loop.paths as paths
    from modules.loop import prompt_store

    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    assert prompt_store.override("planner") == ""
    prompt_store.set_override("planner", "custom planner body {{Goal}}")
    assert prompt_store.override("planner") == "custom planner body {{Goal}}"
    assert prompt_store.clear_override("planner") is True
    assert prompt_store.override("planner") == ""


def test_prompt_override_rejects_unknown_lane(tmp_path, monkeypatch):
    import modules.loop.paths as paths
    from modules.loop import prompt_store

    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    with pytest.raises(ValueError):
        prompt_store.set_override("nope", "body")


def test_wrapup_override_roundtrip(tmp_path, monkeypatch):
    import modules.loop.paths as paths
    from modules.loop import prompt_store

    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    prompt_store.set_wrapup("worker", "task_timeout", "flush everything")
    assert prompt_store.wrapup_override("worker", "task_timeout") == "flush everything"
    assert prompt_store.clear_wrapup("worker", "task_timeout") is True


def test_effective_prompt_honours_override(tmp_path, monkeypatch):
    import modules.loop.paths as paths
    from modules.loop import harness_prompts, prompt_store

    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    default = harness_prompts.effective("worker")
    assert default
    prompt_store.set_override("worker", "operator {{Goal}} {{Scope}} {{WorkDir}}")
    assert harness_prompts.effective("worker", {"Goal": "g", "Scope": "s", "WorkDir": "w"}) == "operator g s w"


def test_loop_engine_mode_defaults_to_harness(monkeypatch):
    import core.config
    from modules.lazy_loop import LOOP_ENGINE_CLASSIC, LOOP_ENGINE_HARNESS, loop_engine_mode

    monkeypatch.setattr(core.config, "load_payload", lambda: {})
    assert loop_engine_mode() == LOOP_ENGINE_HARNESS
    monkeypatch.setattr(core.config, "load_payload", lambda: {"loop_engine": "classic"})
    assert loop_engine_mode() == LOOP_ENGINE_CLASSIC
    monkeypatch.setattr(core.config, "load_payload", lambda: {"loop_engine": "garbage"})
    assert loop_engine_mode() == LOOP_ENGINE_HARNESS


def test_retest_gate_refuses_out_of_scope(monkeypatch):
    import core.config
    from lazyc2.blueprints.loop_console import _retest_gate

    monkeypatch.setattr(
        core.config,
        "load_payload",
        lambda *a, **k: {"scope": ["10.0.0.5"], "scope_enforcement": "enforce"},
    )
    refusal = _retest_gate("task-x")("curl http://10.9.9.9/x")
    assert "not authorized" in refusal


def test_retest_gate_allows_in_scope(monkeypatch):
    import core.config
    from lazyc2.blueprints.loop_console import _retest_gate

    monkeypatch.setattr(
        core.config,
        "load_payload",
        lambda *a, **k: {"scope": ["10.0.0.5"], "scope_enforcement": "enforce"},
    )
    assert _retest_gate("task-x")("curl http://10.0.0.5/x") == ""


def test_retest_gate_fails_closed_when_guard_raises(monkeypatch):
    import modules.lazy_loop
    from lazyc2.blueprints.loop_console import _retest_gate

    class _BrokenGuard:
        def __init__(self, _task_id):
            raise RuntimeError("guard store unreadable")

    monkeypatch.setattr(modules.lazy_loop, "Guard", _BrokenGuard)
    assert "guard unavailable" in _retest_gate("task-x")("id")


def test_question_mutation_routes_enforce_csrf(monkeypatch):
    """Given CSRF enabled, When a question POST lacks a token, Then it is rejected."""
    import types

    from lazyc2.blueprints import session_auth
    from lazyc2.security.csrf import CSRFPolicy

    monkeypatch.setattr(
        session_auth,
        "current_user",
        types.SimpleNamespace(is_authenticated=True, username="operator"),
    )
    app = _app()
    app.config["LAZYOWN_CSRF_POLICY"] = CSRFPolicy()
    app.config["LAZYOWN_CSRF_ENABLED_FN"] = lambda: True
    client = app.test_client()
    answer = client.post("/api/loop/task/t1/questions/q1/answer", json={"text": "yes"})
    cancel = client.post("/api/loop/task/t1/questions/q1/cancel")
    assert answer.status_code == 403
    assert cancel.status_code == 403

"""C2 loop surfaces are mounted and validate their inputs."""

from __future__ import annotations

from flask import Flask

from lazyc2.blueprints.loop_api import control_task, loop_api_bp


def _app() -> Flask:
    app = Flask(__name__)
    app.register_blueprint(loop_api_bp)
    return app


def test_loop_surface_routes_are_mounted():
    rules = {rule.rule for rule in _app().url_map.iter_rules()}
    assert "/api/loop/tasks" in rules
    assert "/api/loop/tasks/<task_id>/control" in rules
    assert "/api/loop/findings" in rules
    assert "/api/loop/approvals" in rules
    assert "/api/loop/approvals/<request_id>/decide" in rules
    assert "/api/loop/triggers" in rules
    assert "/api/loop/evidence/<digest>" in rules


def test_unknown_control_action_is_rejected():
    result = control_task("t0001", "explode")
    assert result["ok"] is False
    assert result["error"] == "unknown action"

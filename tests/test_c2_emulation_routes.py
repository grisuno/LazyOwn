"""Emulation blueprint: routes are mounted and delegate to the facade."""

from __future__ import annotations

from flask import Flask

from lazyc2.blueprints.emulation import emulation_bp


def _app() -> Flask:
    """Build a bare Flask app mounting the emulation blueprint."""
    app = Flask(__name__)
    app.register_blueprint(emulation_bp)
    return app


def test_emulation_routes_are_mounted() -> None:
    rules = {rule.rule for rule in _app().url_map.iter_rules()}
    for route in (
        "/api/emulation/config",
        "/api/emulation/operations",
        "/api/emulation/operations/<op_id>",
        "/api/emulation/operations/<op_id>/<action>",
        "/api/emulation/coverage",
        "/api/emulation/plan/<target>",
    ):
        assert route in rules


def test_unknown_action_is_rejected() -> None:
    app = _app()
    adapter = app.url_map.bind("localhost")
    endpoint, args = adapter.match("/api/emulation/operations/abc123/notanaction", method="POST")
    assert endpoint == "emulation.emulation_operation_action"
    assert args == {"op_id": "abc123", "action": "notanaction"}

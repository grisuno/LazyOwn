"""C2 loop surfaces are mounted and validate their inputs."""

from __future__ import annotations

import ast
import json
from pathlib import Path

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


def test_stop_control_delegates_to_engine_stop(monkeypatch):
    """Given a stop action, When dispatched, Then the engine's stop_task runs."""
    calls: list[tuple[str, str]] = []

    class _Engine:
        def stop_task(self, task_id: str, reason: str = "operator") -> bool:
            calls.append((task_id, reason))
            return True

    monkeypatch.setattr("modules.lazy_loop.LazyLoopEngine", lambda: _Engine())
    result = control_task("t0001", "stop")
    assert result == {"task_id": "t0001", "action": "stop", "ok": True}
    assert calls and calls[0][0] == "t0001"


def test_stop_control_unknown_task_is_reported(monkeypatch):
    """Given an unknown task, When stopped, Then the API reports failure."""

    class _Engine:
        def stop_task(self, task_id: str, reason: str = "operator") -> bool:
            raise KeyError(task_id)

    monkeypatch.setattr("modules.lazy_loop.LazyLoopEngine", lambda: _Engine())
    result = control_task("tmissing", "stop")
    assert result["ok"] is False
    assert result["error"] == "unknown task"


def test_loops_start_forwards_auto_loop_options(monkeypatch):
    """Advanced flags reach the LoopSpec and bad options answer 400."""
    import types

    import flask_login

    import lazyc2.blueprints.loops as loops
    from modules.loop_manager import LoopValidationError

    captured = {}

    class _Manager:
        def start(self, spec, operator=""):
            if spec.options.get("mode") == "boom":
                raise LoopValidationError("mode", "mode must be one of pentest, redteam, ctf")
            captured["spec"] = spec
            captured["operator"] = operator
            return {"id": "a" * 32}

    monkeypatch.setattr(loops, "_loop_manager", _Manager())
    monkeypatch.setattr(flask_login, "current_user", types.SimpleNamespace(username="tester"))
    loops.init_loops_bp(guard=lambda view, needs_csrf: view)
    app = Flask(__name__)
    app.register_blueprint(loops.loops_bp)
    client = app.test_client()
    response = client.post(
        "/api/loops",
        json={
            "kind": "auto_loop",
            "target": "10.0.0.5",
            "goal": "prove it; 'quoted'",
            "rounds": 4,
            "workers": 2,
            "options": {"mode": "ctf", "no_preflight": True, "budget": "rounds=2,toolcalls=5"},
        },
    )
    assert response.status_code == 201
    spec = captured["spec"]
    assert spec.target == "10.0.0.5"
    assert spec.goal == "prove it; 'quoted'"
    assert spec.rounds == 4
    assert spec.options["mode"] == "ctf"
    assert spec.options["no_preflight"] is True
    assert spec.options["budget"] == "rounds=2,toolcalls=5"
    rejected = client.post("/api/loops", json={"kind": "auto_loop", "target": "10.0.0.5", "options": {"mode": "boom"}})
    assert rejected.status_code == 400
    assert rejected.get_json()["field"] == "mode"


def test_surface_parity_docs_are_fresh():
    """Generated Flask route parity docs must match the current blueprint tree."""
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    result = subprocess.run(
        [sys.executable, str(root / "scripts" / "build_surface_parity.py"), "--check"],
        capture_output=True,
        text=True,
        cwd=root,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _decorator_names(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    names: list[str] = []
    for decorator in node.decorator_list:
        if isinstance(decorator, ast.Name):
            names.append(decorator.id)
        elif isinstance(decorator, ast.Attribute):
            names.append(decorator.attr)
        elif isinstance(decorator, ast.Call):
            if isinstance(decorator.func, ast.Name):
                names.append(decorator.func.id)
            elif isinstance(decorator.func, ast.Attribute):
                names.append(decorator.func.attr)
    return names


def test_every_post_route_on_loop_blueprints_uses_csrf_guard():
    """Given the committed surface parity matrix, every POST on loop_console_bp
    and loop_api_bp must carry the shared csrf_guard decorator."""
    root = Path(__file__).resolve().parent.parent
    matrix = json.loads((root / "docs" / "parity-matrix.json").read_text(encoding="utf-8"))
    posts = [
        route
        for route in matrix["routes"]
        if route.get("blueprint") in ("loop_console_bp", "loop_api_bp") and "POST" in (route.get("methods") or [])
    ]
    assert posts, "parity matrix lists no POST routes for loop blueprints"
    trees: dict[str, ast.Module] = {}
    failures: list[str] = []
    for route in posts:
        source = route["file"]
        if source not in trees:
            trees[source] = ast.parse((root / source).read_text(encoding="utf-8"))
        fn = next(
            (
                node
                for node in ast.walk(trees[source])
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == route["handler"]
            ),
            None,
        )
        if fn is None:
            failures.append(f"{route['path']}: handler {route['handler']} not found")
            continue
        if "csrf_guard" not in _decorator_names(fn):
            failures.append(f"{route['path']}: {route['handler']} lacks csrf_guard")
    assert failures == []

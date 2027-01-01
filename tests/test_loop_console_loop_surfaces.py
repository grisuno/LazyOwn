"""Loop Console surfaces for campaign events, persistent cron and world model."""

from __future__ import annotations

import json
import threading
import time

import pytest
from flask import Flask

from lazyc2.blueprints.loop_console import loop_console_bp


def _app() -> Flask:
    """Build a bare Flask app mounting the loop console blueprint."""
    app = Flask(__name__)
    app.register_blueprint(loop_console_bp)
    return app


@pytest.fixture()
def client(monkeypatch):
    """Authenticated test client without CSRF enforcement."""
    import types

    from lazyc2.blueprints import session_auth

    monkeypatch.setattr(session_auth, "current_user", types.SimpleNamespace(is_authenticated=True, username="operator"))
    app = _app()
    app.config["TESTING"] = True
    from lazyc2.security.csrf import CSRFPolicy

    app.config["LAZYOWN_CSRF_POLICY"] = CSRFPolicy()
    app.config["LAZYOWN_CSRF_ENABLED_FN"] = lambda: False
    return app.test_client()


def test_loop_console_routes_mounted():
    rules = {rule.rule for rule in _app().url_map.iter_rules()}
    for route in (
        "/loop/events",
        "/loop/cron",
        "/loop/world",
        "/api/loop/events",
        "/api/loop/events/toggle",
        "/api/loop/events/seed",
        "/api/loop/cron",
        "/api/loop/cron/add",
        "/api/loop/cron/toggle",
        "/api/loop/cron/remove",
        "/api/loop/cron/run",
        "/api/loop/cron/scheduler",
        "/api/loop/world",
        "/api/loop/world/query",
    ):
        assert route in rules


def test_events_api_seed_read_toggle_and_csrf(client, monkeypatch):
    from lazyc2.blueprints import session_auth
    from lazyc2.security.csrf import CSRFPolicy

    seeded = client.post("/api/loop/events/seed", json={})
    assert seeded.status_code == 200
    assert seeded.get_json()["total"] >= 7
    listing = client.get("/api/loop/events?limit=10")
    assert listing.status_code == 200
    payload = listing.get_json()
    assert payload["catalog"]
    assert isinstance(payload["events"], list)
    assert isinstance(payload["triggers"], list)
    toggle = client.post("/api/loop/events/toggle", json={"id": "chain.failed", "enabled": False})
    assert toggle.status_code == 200 and toggle.get_json()["enabled"] is False
    assert client.post("/api/loop/events/toggle", json={"id": "missing"}).status_code == 404
    assert client.post("/api/loop/events/toggle", json={}).status_code == 400
    import types

    monkeypatch.setattr(session_auth, "current_user", types.SimpleNamespace(is_authenticated=True, username="operator"))
    app = _app()
    app.config["LAZYOWN_CSRF_POLICY"] = CSRFPolicy()
    app.config["LAZYOWN_CSRF_ENABLED_FN"] = lambda: True
    assert app.test_client().post("/api/loop/events/toggle", json={"id": "chain.failed"}).status_code == 403


def test_cron_api_add_toggle_run_remove(client, monkeypatch):
    from modules import campaign_cron

    assert client.post("/api/loop/cron/scheduler", json={"action": "stop"}).status_code == 200
    bad = client.post("/api/loop/cron/add", json={"name": "x", "schedule": "nope", "command": "echo hi"})
    assert bad.status_code == 400
    added = client.post(
        "/api/loop/cron/add",
        json={"name": "api_job", "schedule": "every:60", "kind": "command", "command": "echo hi"},
    )
    assert added.status_code == 200
    assert added.get_json()["job"]["name"] == "api_job"
    listing = client.get("/api/loop/cron?limit=10")
    body = listing.get_json()
    assert any(job["name"] == "api_job" for job in body["jobs"])
    assert "scheduler" in body and "runs" in body
    toggled = client.post("/api/loop/cron/toggle", json={"name": "api_job", "enabled": False})
    assert toggled.status_code == 200 and toggled.get_json()["changed"] is True
    assert client.post("/api/loop/cron/toggle", json={"name": "missing"}).status_code == 404
    assert client.post("/api/loop/cron/toggle", json={}).status_code == 400
    ran_called = threading.Event()

    def fake_run_job(name, **_kwargs):
        if name == "api_job":
            ran_called.set()
        return {"ok": True, "name": name, "status": "ok", "detail": "stub"}

    monkeypatch.setattr(campaign_cron, "run_job", fake_run_job)
    run = client.post("/api/loop/cron/run", json={"name": "api_job"})
    assert run.status_code == 202
    assert ran_called.wait(2.0)
    removed = client.post("/api/loop/cron/remove", json={"name": "api_job"})
    assert removed.status_code == 200 and removed.get_json()["removed"] is True
    assert client.post("/api/loop/cron/remove", json={"name": "api_job"}).status_code == 404
    assert client.post("/api/loop/cron/scheduler", json={"action": "bogus"}).status_code == 400
    assert client.post("/api/loop/cron/scheduler", json={"action": "stop"}).status_code == 200


def test_cron_api_csrf_rejects_missing_token(client, monkeypatch):
    import types

    from lazyc2.blueprints import session_auth
    from lazyc2.security.csrf import CSRFPolicy

    monkeypatch.setattr(session_auth, "current_user", types.SimpleNamespace(is_authenticated=True, username="operator"))
    app = _app()
    app.config["LAZYOWN_CSRF_POLICY"] = CSRFPolicy()
    app.config["LAZYOWN_CSRF_ENABLED_FN"] = lambda: True
    for route, body in (
        ("/api/loop/cron/add", {"name": "a", "schedule": "every:60", "command": "x"}),
        ("/api/loop/cron/toggle", {"name": "a", "enabled": False}),
        ("/api/loop/cron/remove", {"name": "a"}),
        ("/api/loop/cron/run", {"name": "a"}),
        ("/api/loop/cron/scheduler", {"action": "stop"}),
    ):
        assert app.test_client().post(route, json=body).status_code == 403, route


def test_world_api_and_query(client, tmp_path, monkeypatch):
    import modules.lazy_loop as loop

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    world = {
        "hosts": {
            "10.0.0.5": {
                "ip": "10.0.0.5",
                "state": "exploited",
                "os_hint": "windows",
                "services": {"445": {"port": 445, "protocol": "tcp", "name": "smb", "state": "open"}},
                "notes": [],
                "last_updated": "2026-01-01T00:00:00",
            }
        },
        "credentials": [{"value": "svc:Secret1!", "host": "10.0.0.5"}],
    }
    (sessions / "world_model.json").write_text(json.dumps(world), encoding="utf-8")
    monkeypatch.setattr(loop, "SESSIONS_DIR", sessions)
    response = client.get("/api/loop/world?budget=600&target=10.0.0.5")
    assert response.status_code == 200
    data = response.get_json()
    assert "world_model hosts=1" in data["header"]
    assert "[hosts]" in data["compact"]
    assert "Secret1!" not in data["compact"]
    assert data["counts"]["hosts"] >= 1
    query = client.get("/api/loop/world/query?q=10.0.0.5&source=world&limit=5")
    assert query.status_code == 200
    assert "10.0.0.5" in query.get_json()["text"]
    assert time.time() > 0

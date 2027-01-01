"""Regression tests for the extracted C2 dashboard blueprints.

Targets the bugs fixed while removing the duplicate monolith routes:

- ``operations`` renders the template variables each page expects
  (``task_groups``/``noise_count``, ``note``, ``event_config``), refreshes
  the session-state snapshot after a notes edit and persists events
  through the single storage helper.
- ``phishing`` serves ``/s/<filename>`` only for registry-registered
  files with an allowed extension or fixed implant stage names, and
  protects ``/webserver-report`` with operator auth.
"""

from __future__ import annotations

import base64
from types import SimpleNamespace

import pytest
from flask import Flask

from lazyc2.blueprints import operations as ops_module
from lazyc2.blueprints import phishing as phish_module
from lazyc2.blueprints import session_auth
from lazyc2.security import auth as auth_module


def _basic(user: str = "op", password: str = "pw") -> dict[str, str]:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture
def operator_app(monkeypatch):
    monkeypatch.setattr(session_auth, "current_user", SimpleNamespace(is_authenticated=True, username="operator"))
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.secret_key = "test-secret"
    app.register_blueprint(ops_module.operations_bp)
    return app


@pytest.fixture
def rendered(monkeypatch):
    captured: dict = {}

    def _capture(template, **context):
        captured["template"] = template
        captured["context"] = context
        return "rendered"

    monkeypatch.setattr(ops_module, "render_template", _capture)
    monkeypatch.setattr(ops_module, "decoy_response", lambda: None)
    return captured


class TestOperationsRendering:
    def test_tasks_page_receives_groups_and_noise(self, operator_app, rendered, monkeypatch):
        tasks = [{"id": 1, "title": "dirb", "description": "", "status": "New", "operator": "op"}]
        monkeypatch.setattr(ops_module, "load_tasks", lambda: tasks)
        response = operator_app.test_client().get("/tasks")
        assert response.status_code == 200
        assert rendered["template"] == "tasks.html"
        assert rendered["context"]["tasks"] == tasks
        assert "task_groups" in rendered["context"]
        assert "noise_count" in rendered["context"]

    def test_view_note_passes_note_object(self, operator_app, rendered, monkeypatch):
        monkeypatch.setattr(ops_module, "load_note", lambda: {"content": "hello"})
        response = operator_app.test_client().get("/view_note")
        assert response.status_code == 200
        assert rendered["context"]["note"] == {"content": "hello"}

    def test_notes_post_saves_and_refreshes_session_state(self, operator_app, monkeypatch):
        saved: list[str] = []
        refreshed: list[bool] = []
        monkeypatch.setattr(ops_module, "save_note", saved.append)
        import modules.session_state as session_state

        monkeypatch.setattr(session_state, "refresh", lambda: refreshed.append(True) or {})
        response = operator_app.test_client().post("/notes", data={"content": "new note"})
        assert response.status_code == 302
        assert saved == ["new note"]
        assert refreshed == [True]

    def test_event_config_post_persists_full_event(self, operator_app, monkeypatch):
        stored: list[dict] = []
        monkeypatch.setattr(ops_module, "load_event_config", lambda: {"events": []})
        monkeypatch.setattr(ops_module, "save_event_config", stored.append)
        response = operator_app.test_client().post(
            "/event_config_view",
            data={
                "title": "loot",
                "description": "desc",
                "src_path": "sessions/loot",
                "size": "42",
                "outputtype": "txt",
                "outputtodelete": "sessions/tmp.txt",
                "prompt": "watch loot",
                "status": "New",
            },
        )
        assert response.status_code == 302
        event = stored[0]["events"][0]
        assert event["name"] == "loot"
        assert event["src_path"] == "sessions/loot"
        assert event["size"] == 42
        assert event["prompt"] == "watch loot"
        assert event["outputtodelete"] == "sessions/tmp.txt"


@pytest.fixture
def phishing_app(tmp_path, monkeypatch):
    auth_module.set_boot_credentials("op", "pw")
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    registry: dict = {}
    monkeypatch.setattr(phish_module, "load_short_urls", lambda: dict(registry))
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SESSIONS_DIR"] = str(sessions)
    app.config["ALLOWED_EXTENSIONS"] = {"txt", "enc", "exe"}
    app.register_blueprint(phish_module.redirect_bp)
    return app, app.test_client(), registry, sessions


class TestStageFileServing:
    def _register(self, registry, sessions, filename, active=True):
        target = sessions / filename
        target.write_text("payload", encoding="utf-8")
        registry["abc123"] = {"original_url": f"https://example.com/{filename}", "active": active}
        return target

    def test_registered_allowed_extension_served(self, phishing_app):
        _app, client, registry, sessions = phishing_app
        self._register(registry, sessions, "loot.txt")
        assert client.get("/s/loot.txt").status_code == 200

    def test_registered_disallowed_extension_blocked(self, phishing_app):
        _app, client, registry, sessions = phishing_app
        self._register(registry, sessions, "loot.pdf")
        assert client.get("/s/loot.pdf").status_code == 404

    def test_inactive_registration_blocked(self, phishing_app):
        _app, client, registry, sessions = phishing_app
        self._register(registry, sessions, "loot.txt", active=False)
        assert client.get("/s/loot.txt").status_code == 403

    def test_unregistered_session_file_blocked(self, phishing_app):
        _app, client, _registry, sessions = phishing_app
        (sessions / "stolen.exe").write_text("secret", encoding="utf-8")
        assert client.get("/s/stolen.exe").status_code == 403

    def test_fixed_stage_file_served(self, phishing_app):
        _app, client, _registry, sessions = phishing_app
        (sessions / "payload.bin").write_text("stage", encoding="utf-8")
        assert client.get("/s/payload.bin").status_code == 200

    def test_traversal_rejected(self, phishing_app):
        _app, client, _registry, _sessions = phishing_app
        assert client.get("/s/..%2Fpayload.bin").status_code == 404

    def test_webserver_report_requires_auth(self, phishing_app):
        _app, client, _registry, _sessions = phishing_app
        assert client.get("/webserver-report").status_code == 401

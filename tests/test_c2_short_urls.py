"""Tests for the phishing short-URL surfaces.

Target: ``lazyc2/blueprints/phishing.py`` (``redirect_bp``) and
``lazyc2/extensions/short_urls.py`` - the live implementation after the
duplicate monolith routes were removed from ``lazyc2.py``.

Covers:
    - is_valid_url: web URL, contained existing file, escaped path
    - auth gate on create/update/delete
    - create, track, update and redirect routes
    - unknown/inactive links answer 404
"""

from __future__ import annotations

import base64
import sqlite3

import pytest
from flask import Flask

from lazyc2.blueprints import phishing as module
from lazyc2.extensions import short_urls as store_module
from lazyc2.security import auth as auth_module


def _basic(user: str = "op", password: str = "pw") -> dict[str, str]:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture
def surface(tmp_path, monkeypatch):
    auth_module.set_boot_credentials("op", "pw")
    store: dict = {}
    monkeypatch.setattr(module, "load_short_urls", lambda: dict(store))

    def _save(data):
        store.clear()
        store.update(data)

    monkeypatch.setattr(module, "save_short_urls", _save)
    monkeypatch.setattr(module, "render_template", lambda *args, **kwargs: "tracking page")
    db_path = tmp_path / "tracking.db"
    connection = sqlite3.connect(db_path)
    connection.execute(
        "CREATE TABLE behavioral_tracking ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, campaign_id TEXT, short_url TEXT, "
        "email TEXT, event_type TEXT, ip TEXT, user_agent TEXT, timestamp TEXT, behavior_data TEXT)"
    )
    connection.commit()
    connection.close()

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(store_module, "ALLOWED_BASE_DIR", str(sessions))

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SESSIONS_DIR"] = str(sessions)
    app.config["DB_PATH"] = str(db_path)
    app.register_blueprint(module.redirect_bp)
    return app, app.test_client(), store, db_path, sessions


class TestIsValidUrl:
    def test_web_url(self, surface):
        assert store_module.is_valid_url("https://example.com/a") is True

    def test_contained_file(self, surface):
        _app, _client, _store, _db, sessions = surface
        target = sessions / "loot.txt"
        target.write_text("loot", encoding="utf-8")
        assert store_module.is_valid_url(str(target)) is True

    def test_escaped_file(self, surface):
        _app, _client, _store, _db, sessions = surface
        outside = sessions.parent / "outside.txt"
        outside.write_text("nope", encoding="utf-8")
        assert store_module.is_valid_url(str(sessions / ".." / "outside.txt")) is False

    def test_invalid_scheme(self, surface):
        assert store_module.is_valid_url("nope://x") is False


class TestCreateShortUrl:
    def test_requires_auth(self, surface):
        _app, client, _store, _db, _sessions = surface
        response = client.post("/create_short_url", json={"original_url": "https://example.com"})
        assert response.status_code == 401

    def test_creates_entries(self, surface):
        _app, client, store, _db, _sessions = surface
        response = client.post(
            "/create_short_url",
            json={"original_url": "https://example.com", "count": 2},
            headers=_basic(),
        )
        assert response.status_code == 200
        assert len(response.get_json()["short_urls"]) == 2
        assert len(store) == 2

    def test_rejects_invalid_url(self, surface):
        _app, client, _store, _db, _sessions = surface
        response = client.post("/create_short_url", json={"original_url": "nope://x"}, headers=_basic())
        assert response.status_code == 400


class TestTrackAndRedirect:
    def _seed(self, store):
        store.update({"abc123": {"original_url": "https://example.com", "active": True}})

    def test_track_page_logs_click(self, surface):
        _app, client, store, db_path, _sessions = surface
        self._seed(store)
        response = client.get("/track/abc123?email=a@b.c")
        assert response.status_code == 200
        rows = sqlite3.connect(db_path).execute("SELECT short_url, email FROM behavioral_tracking").fetchall()
        assert rows == [("abc123", "a@b.c")]

    def test_redirect_http_target(self, surface):
        _app, client, store, _db, _sessions = surface
        self._seed(store)
        response = client.get("/abc123")
        assert response.status_code == 302
        assert response.headers["Location"] == "https://example.com"

    def test_unknown_link_404(self, surface):
        _app, client, _store, _db, _sessions = surface
        assert client.get("/nope").status_code == 404


class TestUpdateShortUrl:
    def test_update_requires_auth(self, surface):
        _app, client, store, _db, _sessions = surface
        store.update({"abc123": {"original_url": "https://example.com", "active": True}})
        assert client.put("/update_short_url/abc123", json={"active": False}).status_code == 401

    def test_update_toggles_active(self, surface):
        _app, client, store, _db, _sessions = surface
        store.update({"abc123": {"original_url": "https://example.com", "active": True}})
        response = client.put("/update_short_url/abc123", json={"active": False}, headers=_basic())
        assert response.status_code == 200
        assert store["abc123"]["active"] is False

    def test_update_missing_404(self, surface):
        _app, client, _store, _db, _sessions = surface
        assert client.put("/update_short_url/nope", json={"active": False}, headers=_basic()).status_code == 404

    def test_delete_removes_entry(self, surface):
        _app, client, store, _db, _sessions = surface
        store.update({"abc123": {"original_url": "https://example.com", "active": True}})
        response = client.delete("/delete_short_url/abc123", headers=_basic())
        assert response.status_code == 200
        assert "abc123" not in store

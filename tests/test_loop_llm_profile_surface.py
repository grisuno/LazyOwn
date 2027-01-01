"""Local Qwen profile and metric surfaces: Flask routes and configurator."""

from __future__ import annotations

import types

import pytest
from flask import Blueprint, Flask

from lazyc2.blueprints.configurator import configurator_bp
from lazyc2.blueprints.loop_console import loop_console_bp
from modules.loop import surface_manifest


@pytest.fixture()
def payload_store(monkeypatch):
    store = {"payload": {"rhost": "127.0.0.1"}}

    def _load(target=None):
        return dict(store["payload"])

    def _save(data, target=None):
        store["payload"] = dict(data)

    import core.config

    monkeypatch.setattr(core.config, "load_payload", _load)
    monkeypatch.setattr(core.config, "save_payload", _save)
    import modules.orchestrator_config as config

    config.reset()
    yield store
    config.reset()
    config.reload()


def _app() -> Flask:
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SECRET_KEY"] = "test-secret"
    app.register_blueprint(configurator_bp)
    app.register_blueprint(loop_console_bp)
    auth_bp = Blueprint("auth", __name__)

    @auth_bp.route("/login")
    def login():
        return "login"

    app.register_blueprint(auth_bp)
    return app


def _auth(monkeypatch):
    import lazyc2.blueprints.session_auth as session_auth

    monkeypatch.setattr(session_auth, "current_user", types.SimpleNamespace(is_authenticated=True, username="operator"))


def test_manifest_exposes_llm_profile_surface():
    surface = surface_manifest.by_key("llm")
    assert surface is not None
    assert surface.page == "/loop/llm"
    assert "/api/loop/llm/profile" in surface.api
    assert surface.cli == "lazy_llm"
    assert surface.tui_tab == "Config"
    assert surface.gui == "loops.model"


def test_flask_llm_profile_get_and_post(payload_store, monkeypatch):
    _auth(monkeypatch)
    client = _app().test_client()
    response = client.get("/api/loop/llm/profile")
    assert response.status_code == 200
    body = response.get_json()
    assert body["profile"]["context_tokens"] == 65536
    assert body["profile"]["enable_thinking"] is False
    assert "metrics" in body and "scheduler" in body
    updated = client.post("/api/loop/llm/profile", json={"profile": {"prompt_tokens": 2048, "seed": 7}})
    assert updated.status_code == 200
    profile = updated.get_json()["profile"]
    assert profile["prompt_tokens"] == 2048
    assert profile["seed"] == 7
    bad = client.post("/api/loop/llm/profile", json={"profile": {"unknown": 1}})
    assert bad.status_code == 400
    invalid = client.post("/api/loop/llm/profile", json={"profile": {"kv_cache_type": "nope"}})
    assert invalid.status_code == 400


def test_configurator_local_llm_snapshot_and_apply(payload_store):
    from modules.loop import configurator

    snapshot = configurator.snapshot()
    assert snapshot["local_llm"]["context_tokens"] == 65536
    result = configurator.apply({"local_llm": {"response_tokens": 900, "flash_attention": False}})
    assert "local_llm" in result["applied"]
    assert result["local_llm"]["response_tokens"] == 900
    assert result["local_llm"]["flash_attention"] is False
    with pytest.raises(KeyError):
        configurator.apply({"local_llm": {"bad_key": 1}})
    with pytest.raises(ValueError):
        configurator.apply({"local_llm": {"enable_thinking": "nope"}})


def test_llm_page_includes_profile_and_metrics_controls():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    template = (root / "templates" / "loop_llm.html").read_text(encoding="utf-8")
    assert "Local Qwen profile" in template
    assert "Runtime metrics" in template
    assert "/api/loop/llm/profile" in template
    assert "lz-save-profile" in template

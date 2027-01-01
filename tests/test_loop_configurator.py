"""Loop configurator service and Flask surface route tests."""

from __future__ import annotations

from pathlib import Path

import types

import pytest
from flask import Blueprint, Flask

from lazyc2.blueprints.configurator import configurator_bp

_REPO_ROOT = Path(__file__).resolve().parent.parent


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

    config.reload()
    yield store
    config.reload()


def _app() -> Flask:
    from flask_login import LoginManager

    app = Flask(
        __name__,
        template_folder=str(_REPO_ROOT / "templates"),
        static_folder=str(_REPO_ROOT / "static"),
    )
    app.config["TESTING"] = True
    app.config["SECRET_KEY"] = "test-secret"
    login_manager = LoginManager(app)
    login_manager.user_loader(lambda _uid: None)
    app.register_blueprint(configurator_bp)
    auth_bp = Blueprint("auth", __name__)

    @auth_bp.route("/login")
    def login():
        return "login"

    app.register_blueprint(auth_bp)
    return app


def test_configurator_routes_are_mounted():
    rules = {rule.rule for rule in _app().url_map.iter_rules()}
    for route in (
        "/loop/configurator",
        "/loop/config",
        "/loop/skills",
        "/api/loop/options",
        "/api/loop/skills",
        "/api/loop/configurator",
    ):
        assert route in rules


def test_snapshot_exposes_every_configurator_section(payload_store):
    from modules.loop import configurator

    data = configurator.snapshot()
    assert data["schema"] == "loop-configurator/v1"
    assert data["config"]["loop_engine"] in ("harness", "classic")
    assert data["config"]["profile"] == "default"
    assert data["config"]["confirm_destructive"] is True
    assert {"default", "stealth", "lab", "gym"} <= set(data["config"]["profiles"])
    assert data["launch"]["schema"] == "loop-launch/v1"
    assert data["destructive"]["schema"] == "loop-destructive/v1"
    assert "skill_pack" in data["selectors"]["available"]
    for key in ("pacing", "limits", "budget", "environment", "termination", "progress"):
        assert isinstance(data[key], dict) and data[key]


def test_apply_updates_profiles_skills_selectors_pacing_and_gate(payload_store):
    from modules import orchestrator_config as config
    from modules.loop import configurator, skills

    result = configurator.apply(
        {
            "profile": "gym",
            "confirm_destructive": False,
            "skills": {"web": False, "labs": True},
            "selectors": {"skill_pack": False},
            "pacing": {"jitter_pct_min": 5, "jitter_pct_max": 15, "max_delay_sec": 2.5},
        }
    )
    assert set(result["applied"]) == {"profile", "confirm_destructive", "skills", "selectors", "pacing"}
    assert result["config"]["profile"] == "gym"
    assert result["config"]["confirm_destructive"] is False
    assert "web" not in result["skills"]["enabled"]
    assert "labs" not in skills.disabled_skill_ids()
    assert "labs" not in result["skills"]["enabled"]
    labs_row = next(row for row in skills.list_skills() if row["skill_id"] == "labs")
    assert labs_row["available"] is False
    assert "labs" in skills.catalogue(lab="gym_ad_lab_chain")["enabled"]
    assert result["selectors"]["toggles"]["skill_pack"] is False
    assert result["pacing"]["jitter_pct_min"] == 5
    assert result["pacing"]["max_delay_sec"] == 2.5
    assert config.active_profile() == "gym"
    assert skills.disabled_skill_ids() == {"web"}
    assert payload_store["payload"]["orchestrator"]["confirm_destructive"] is False


def test_apply_validates_before_writing_any_section(payload_store):
    from modules.loop import configurator, skills

    with pytest.raises(KeyError, match="unknown skill"):
        configurator.apply({"confirm_destructive": False, "skills": {"unknown": True}})
    assert skills.disabled_skill_ids() == set()
    assert configurator.snapshot()["config"]["confirm_destructive"] is True
    with pytest.raises(ValueError, match="unknown configurator key"):
        configurator.apply({"explode": True})
    with pytest.raises(KeyError, match="unknown profile"):
        configurator.apply({"profile": "nope"})
    with pytest.raises(KeyError, match="unknown selector"):
        configurator.apply({"selectors": {"nope": True}})
    with pytest.raises(ValueError, match="non-negative"):
        configurator.apply({"pacing": {"jitter_pct_min": -1}})
    with pytest.raises(KeyError, match="not editable"):
        configurator.apply({"pacing": {"secret": 1}})
    with pytest.raises(ValueError, match="loop_engine"):
        configurator.apply({"loop_engine": "turbo"})


def test_flask_api_reads_and_updates_state(payload_store, monkeypatch):
    import lazyc2.blueprints.session_auth as session_auth

    monkeypatch.setattr(
        session_auth, "current_user", types.SimpleNamespace(is_authenticated=True, username="operator")
    )
    client = _app().test_client()
    options = client.get("/api/loop/options")
    assert options.status_code == 200
    options_body = options.get_json()
    assert options_body["schema"] == "loop-launch/v1"
    assert options_body["destructive"]["schema"] == "loop-destructive/v1"
    skills_resp = client.get("/api/loop/skills")
    assert skills_resp.status_code == 200
    assert skills_resp.get_json()["enabled"][0] == "web"
    toggled = client.post("/api/loop/skills", json={"skill_id": "web", "enabled": False})
    assert toggled.status_code == 200
    assert "web" not in toggled.get_json()["enabled"]
    bad = client.post("/api/loop/skills", json={"skill_id": "nope", "enabled": True})
    assert bad.status_code == 400
    applied = client.post("/api/loop/configurator", json={"confirm_destructive": False})
    assert applied.status_code == 200
    assert applied.get_json()["config"]["confirm_destructive"] is False
    rejected = client.post("/api/loop/configurator", json={"explode": True})
    assert rejected.status_code == 400
    snapshot = client.get("/api/loop/configurator")
    assert snapshot.status_code == 200
    assert snapshot.get_json()["config"]["confirm_destructive"] is False


def test_pages_render_and_require_operator_session(payload_store, monkeypatch):
    import lazyc2.blueprints.session_auth as session_auth

    anonymous = _app().test_client()
    response = anonymous.get("/loop/skills")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/login")
    import lazyc2.blueprints.configurator as configurator_bp_module

    monkeypatch.setattr(
        session_auth, "current_user", types.SimpleNamespace(is_authenticated=True, username="operator")
    )
    monkeypatch.setattr(
        configurator_bp_module, "render_template", lambda name, **context: f"page:{name}"
    )
    client = _app().test_client()
    skills_page = client.get("/loop/skills")
    assert skills_page.status_code == 200
    assert skills_page.data == b"page:loop_skills.html"
    config_page = client.get("/loop/configurator")
    assert config_page.status_code == 200
    assert config_page.data == b"page:loop_configurator.html"
    assert "Skill packs" in (_REPO_ROOT / "templates" / "loop_skills.html").read_text(encoding="utf-8")
    assert "Configurator" in (_REPO_ROOT / "templates" / "loop_configurator.html").read_text(encoding="utf-8")

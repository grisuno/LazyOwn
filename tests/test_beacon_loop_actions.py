"""Editable YAML beacon_loop action ladder: store, planner, configurator, TUI."""

from __future__ import annotations

import types
from pathlib import Path

import pytest
import yaml

from modules import beacon_loop, beacon_loop_actions

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SOURCE_YAML = _REPO_ROOT / "config" / "beacon_loop.yaml"


@pytest.fixture()
def actions_doc(tmp_path, monkeypatch):
    target = tmp_path / "beacon_loop.yaml"
    target.write_text(_SOURCE_YAML.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setenv("LAZYOWN_BEACON_LOOP_ACTIONS", str(target))
    beacon_loop_actions.reset_cache()
    yield target
    monkeypatch.delenv("LAZYOWN_BEACON_LOOP_ACTIONS", raising=False)
    beacon_loop_actions.reset_cache()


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


@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    from modules.loop import paths as loop_paths

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    return tmp_path


def _raw(doc: Path) -> dict:
    return yaml.safe_load(doc.read_text(encoding="utf-8"))


def test_document_ladder_matches_shipped_yaml(actions_doc):
    linux = dict(beacon_loop_actions.ladder("linux"))
    windows = dict(beacon_loop_actions.ladder("windows"))
    assert linux["privesc"] == ["escalatelin:"]
    assert windows["privesc"] == ["bof:probofs_sudo", "blister:load", "bof:probofs_iat_resolve"]
    assert linux["exfil"] == ["exfil:/etc/passwd", "exfil:/etc/shadow"]
    assert windows["exfil"] == ["exfil:%USERPROFILE%\\Desktop"]
    assert windows["awareness"][0] == "whoami /all"
    assert "id" in linux["awareness"]
    catalogue = beacon_loop_actions.catalogue()
    assert catalogue["schema"] == "beacon-loop-actions/v1"
    assert catalogue["phases"][0] == "awareness"
    assert catalogue["platforms"]["windows"]["privesc"][-1] == "bof:probofs_iat_resolve"


def test_validate_action_policy(actions_doc):
    assert beacon_loop_actions.validate_action(" bof:probofs_iat_resolve ") == "bof:probofs_iat_resolve"
    assert beacon_loop_actions.validate_action("id") == "id"
    assert beacon_loop_actions.validate_action("cat /etc/passwd") == "cat /etc/passwd"
    for bad in ("", "   ", "id; whoami", "cat /etc/passwd | sh", "rm -rf /", "x" * 500, "id\nwhoami"):
        with pytest.raises(ValueError):
            beacon_loop_actions.validate_action(bad)


def test_mutations_roundtrip_and_drive_the_planner(actions_doc):
    catalogue = beacon_loop_actions.add_action("windows", "privesc", "bof:probofs_getsystem")
    assert catalogue["platforms"]["windows"]["privesc"][-1] == "bof:probofs_getsystem"
    assert "bof:probofs_getsystem" in _raw(actions_doc)["platforms"]["windows"]["privesc"]
    ladder = dict(beacon_loop.playbook_ladder("privesc", "windows"))
    assert ladder["privesc"][-1] == "bof:probofs_getsystem"

    with pytest.raises(ValueError, match="already present"):
        beacon_loop_actions.add_action("windows", "privesc", "bof:probofs_getsystem")

    beacon_loop_actions.update_action("windows", "privesc", 3, "bof:probofs_getsystem2")
    assert beacon_loop_actions.phase_commands("windows", "privesc")[3] == "bof:probofs_getsystem2"

    beacon_loop_actions.remove_action("windows", "privesc", 3)
    assert "bof:probofs_getsystem2" not in beacon_loop_actions.phase_commands("windows", "privesc")

    beacon_loop_actions.set_actions("linux", "awareness", ["id", "hostname"])
    assert beacon_loop_actions.phase_commands("linux", "awareness") == ["id", "hostname"]

    with pytest.raises(ValueError, match="out of range"):
        beacon_loop_actions.remove_action("linux", "awareness", 9)
    with pytest.raises(ValueError, match="unknown platform"):
        beacon_loop_actions.add_action("macos", "privesc", "id")
    with pytest.raises(ValueError, match="unknown phase"):
        beacon_loop_actions.add_action("linux", "mine", "id")


def test_shell_allowlist_and_validation_follow_the_document(actions_doc):
    beacon_loop_actions.add_action("linux", "awareness", "cat /etc/hostname")
    assert beacon_loop._validate_candidate("cat /etc/hostname") == "cat /etc/hostname"
    assert beacon_loop._validate_candidate("curl http://x") is None
    beacon_loop_actions.set_actions("linux", "awareness", ["id"])
    assert beacon_loop._validate_candidate("cat /etc/hostname") is None


def test_goal_gates_come_from_the_document(actions_doc):
    assert "persistence" in dict(beacon_loop.playbook_ladder("persist on reboot", "linux"))
    assert "exfil" not in dict(beacon_loop.playbook_ladder("just look around", "linux"))
    raw = _raw(actions_doc)
    raw["phase_gates"]["exfil"] = ["secretstuff"]
    actions_doc.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    beacon_loop_actions.reset_cache()
    assert "exfil" in dict(beacon_loop.playbook_ladder("grab secretstuff now", "linux"))
    assert "exfil" not in dict(beacon_loop.playbook_ladder("exfil the data", "linux"))


def test_unquoted_yaml_colon_entry_fails_closed_and_planner_falls_back(actions_doc):
    raw = _raw(actions_doc)
    raw["platforms"]["windows"]["privesc"] = ["bof:probofs_sudo"]
    raw["platforms"]["linux"]["discovery"] = [{"netconfig": None}]
    actions_doc.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    beacon_loop_actions.reset_cache()
    with pytest.raises(beacon_loop_actions.BeaconActionsError):
        beacon_loop_actions.load_document()
    ladder = dict(beacon_loop.playbook_ladder("privesc", "windows"))
    assert ladder["privesc"] == list(beacon_loop.WINDOWS_PRIVESC_COMMANDS)


def test_configurator_snapshot_and_apply_manage_beacon_loop(actions_doc, payload_store):
    from modules.loop import configurator

    snapshot = configurator.snapshot()
    assert snapshot["beacon_loop"]["schema"] == "beacon-loop-actions/v1"
    assert "bof:probofs_iat_resolve" in snapshot["beacon_loop"]["platforms"]["windows"]["privesc"]

    result = configurator.apply(
        {"beacon_loop": {"op": "add", "platform": "linux", "phase": "privesc", "command": "bof:probofs_iat_resolve"}}
    )
    assert "beacon_loop" in result["applied"]
    assert result["beacon_loop"]["platforms"]["linux"]["privesc"][-1] == "bof:probofs_iat_resolve"

    with pytest.raises(ValueError):
        configurator.apply({"confirm_destructive": False, "beacon_loop": {"op": "add", "platform": "linux", "phase": "privesc", "command": "rm -rf /"}})
    assert configurator.snapshot()["config"]["confirm_destructive"] is True


def test_flask_configurator_route_edits_beacon_loop(actions_doc, payload_store, monkeypatch):
    from flask import Blueprint, Flask
    from flask_login import LoginManager

    import lazyc2.blueprints.session_auth as session_auth
    from lazyc2.blueprints.configurator import configurator_bp
    from lazyc2.security.csrf import CSRFPolicy

    monkeypatch.setattr(
        session_auth, "current_user", types.SimpleNamespace(is_authenticated=True, username="operator")
    )
    app = Flask(
        __name__,
        template_folder=str(_REPO_ROOT / "templates"),
        static_folder=str(_REPO_ROOT / "static"),
    )
    app.config["TESTING"] = True
    app.config["SECRET_KEY"] = "test-secret"
    app.config["LAZYOWN_CSRF_POLICY"] = CSRFPolicy()
    app.config["LAZYOWN_CSRF_ENABLED_FN"] = lambda: True
    app.config["LAZYOWN_CSRF_BASIC_AUTH_FN"] = lambda: True
    login_manager = LoginManager(app)
    login_manager.user_loader(lambda _uid: None)
    app.register_blueprint(configurator_bp)
    auth_bp = Blueprint("auth", __name__)

    @auth_bp.route("/login")
    def login():
        return "login"

    app.register_blueprint(auth_bp)
    client = app.test_client()

    ok = client.post(
        "/api/loop/configurator",
        json={"beacon_loop": {"op": "add", "platform": "windows", "phase": "privesc", "command": "bof:probofs_getsystem"}},
    )
    assert ok.status_code == 200
    body = ok.get_json()
    assert "beacon_loop" in body["applied"]
    assert body["beacon_loop"]["platforms"]["windows"]["privesc"][-1] == "bof:probofs_getsystem"

    bad = client.post(
        "/api/loop/configurator",
        json={"beacon_loop": {"op": "add", "platform": "windows", "phase": "privesc", "command": "id; whoami"}},
    )
    assert bad.status_code == 400
    assert "detail" in bad.get_json()


def test_orchestrator_beacon_tab_methods(actions_doc, payload_store, sandbox):
    import asyncio

    from cli.lazy_orchestrator import LazyOrchestratorApp

    async def _drive() -> None:
        app = LazyOrchestratorApp()
        async with app.run_test() as pilot:
            await pilot.pause(0.4)
            table = app.query_one("#beacon-actions-table")
            assert table.row_count == len(app.beacon_action_rows())
            assert app.add_beacon_action("windows", "privesc", "bof:probofs_getsystem") is not None
            key = "windows|privesc|3"
            row = app.beacon_action_row(key)
            assert row and row["command"] == "bof:probofs_getsystem"
            assert app.update_beacon_action("windows", "privesc", 3, "bof:probofs_getsystem2") is not None
            assert app.add_beacon_action("windows", "privesc", "id; whoami") is None
            assert app.remove_beacon_action("windows", "privesc", 3) is not None
            assert app.beacon_action_row("windows|privesc|3") is None

    asyncio.run(_drive())
    assert "bof:probofs_getsystem" not in _raw(actions_doc)["platforms"]["windows"]["privesc"]

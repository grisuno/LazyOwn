"""Unit tests for the beacon inspection blueprint.

The blueprint reads every runtime dependency (results, BlackSand client
registry, history reader) from the Flask app config, so these tests mount
it on a bare app and swap the config values instead of importing the
monolith.
"""

from __future__ import annotations

import base64

import pytest
from flask import Flask

from lazyc2.blueprints import beacons


@pytest.fixture
def app():
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["LAZYOWN_BEACON_RESULTS"] = {
        "abc": {"client": "windows", "ips": "10.0.0.5"},
        "memory-only": {"client": "linux", "ips": "-"},
    }
    app.config["LAZYOWN_BSB_BEACON_CLIENTS"] = set()
    app.config["LAZYOWN_BEACON_READ_RECORDS"] = lambda cid: (
        [{"cmd": "whoami", "out": "nt authority"}] if cid == "abc" else []
    )
    beacons.beacons_bp._got_registered_once = False
    app.register_blueprint(beacons.beacons_bp)
    return app


@pytest.fixture
def client(app, monkeypatch):
    monkeypatch.setattr("lazyc2.security.auth.check_auth", lambda username, password: True)
    return app.test_client()


def _headers() -> dict[str, str]:
    token = base64.b64encode(b"operator:secret").decode()
    return {"Authorization": f"Basic {token}"}


def test_results_history_from_injected_reader(client):
    response = client.get("/api/beacon_results/abc", headers=_headers())

    assert response.status_code == 200
    assert response.get_json() == {"client_id": "abc", "records": [{"cmd": "whoami", "out": "nt authority"}]}


def test_results_fall_back_to_memory(client):
    response = client.get("/api/beacon_results/memory-only", headers=_headers())

    assert response.status_code == 200
    assert response.get_json()["records"] == [{"client": "linux", "ips": "-"}]


@pytest.mark.parametrize("client_id", ["bad$id", "a.b"])
def test_invalid_client_id_rejected(client, client_id):
    response = client.get(f"/api/beacon_results/{client_id}", headers=_headers())

    assert response.status_code == 400
    assert response.get_json() == {"error": "Invalid client_id"}


def test_safe_client_id_accepts_alnum_dash_underscore(app):
    with app.app_context():
        assert beacons._safe_client_id("beacon-1_A") == "beacon-1_A"
        assert beacons._safe_client_id("beacon/1") is None
        assert beacons._safe_client_id("") is None


def test_menu_payload_composition(app, client, monkeypatch):
    monkeypatch.setattr(beacons, "_detect_beacon_type", lambda safe_id, platform: ("c_beacon", "Windows C beacon"))
    monkeypatch.setattr(beacons, "_beacon_capabilities", lambda beacon_type: {"bof": True})
    monkeypatch.setattr(beacons, "_beacon_menu_bofs", lambda capabilities: [{"name": "desktop"}])
    monkeypatch.setattr(beacons, "_beacon_menu_playbooks", lambda: [{"name": "golden"}])

    response = client.get("/api/beacon_menu/abc", headers=_headers())
    payload = response.get_json()

    assert response.status_code == 200
    assert payload["client_id"] == "abc"
    assert payload["ip"] == "10.0.0.5"
    assert payload["platform"] == "windows"
    assert payload["beacon_type"] == "c_beacon"
    assert payload["type_label"] == "Windows C beacon"
    assert payload["capabilities"] == {"bof": True}
    assert payload["bofs"] == [{"name": "desktop"}]
    assert payload["playbooks"] == [{"name": "golden"}]
    assert isinstance(payload["beacon_commands"], list)


def test_menu_invalid_id_rejected(client):
    response = client.get("/api/beacon_menu/a%20b", headers=_headers())

    assert response.status_code == 400


class _RecordingLimiter:
    def __init__(self) -> None:
        self.specs: list[str] = []

    def limit(self, spec):
        def decorate(view):
            self.specs.append(spec)
            return view

        return decorate


def test_init_beacons_bp_applies_limits_once(app):
    limiter = _RecordingLimiter()

    beacons.init_beacons_bp(app, limiter)
    beacons.init_beacons_bp(app, limiter)

    assert limiter.specs == ["120 per minute", "120 per minute"]


def test_init_beacons_bp_without_limiter_is_noop(app):
    beacons.init_beacons_bp(app, None)
    assert "beacons.api_beacon_results" not in app.extensions.get("lazyown_limited_endpoints", set())

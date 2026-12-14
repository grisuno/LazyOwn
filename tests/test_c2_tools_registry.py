"""Tests for the custom tool registry and its management blueprint."""

from __future__ import annotations

import base64

import pytest
from flask import Flask

from lazyc2.blueprints import tools
from lazyc2.tools_registry import ToolNotFound, ToolRegistry, ToolValidationError, render_command


@pytest.fixture
def registry(tmp_path):
    return ToolRegistry(tmp_path / "tools")


def test_save_get_and_list_roundtrip(registry):
    stored = registry.save("portscan", "nmap -sV {rhost}", ["scan"], True)

    assert stored == {"toolname": "portscan", "command": "nmap -sV {rhost}", "trigger": ["scan"], "active": True}
    assert registry.names() == ["portscan.tool"]
    assert registry.get("portscan")["command"] == "nmap -sV {rhost}"
    listed = registry.list()
    assert len(listed) == 1
    assert listed[0]["filename"] == "portscan.tool"
    assert not list((registry.directory).glob("*.tmp"))


@pytest.mark.parametrize("name", ["", "../escape", "a/b", "a b"])
def test_invalid_names_rejected(registry, name):
    with pytest.raises(ToolValidationError):
        registry.save(name, "id", [], True)


def test_missing_tool_raises(registry):
    with pytest.raises(ToolNotFound):
        registry.get("ghost")
    with pytest.raises(ToolNotFound):
        registry.delete("ghost")


def test_corrupt_document_is_skipped_and_unreadable(registry):
    registry.save("good", "id", [], True)
    (registry.directory / "broken.tool").write_text("{not json", encoding="utf-8")
    (registry.directory / "array.tool").write_text("[1, 2]", encoding="utf-8")

    assert [entry["toolname"] for entry in registry.list()] == ["good"]
    with pytest.raises(ToolNotFound):
        registry.get("broken")


def test_delete_removes_only_the_target(registry):
    registry.save("keep", "id", [], True)
    registry.save("drop", "id", [], True)

    registry.delete("drop")

    assert registry.names() == ["keep.tool"]


def test_render_command_substitutes_known_placeholders():
    rendered = render_command("curl {rhost}:{rport}/{missing}", {"rhost": "10.0.0.5", "rport": 80})
    assert rendered == "curl 10.0.0.5:80/{missing}"


@pytest.fixture
def app(tmp_path):
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["LAZYOWN_TOOLS_DIR"] = str(tmp_path / "tools")
    app.config["LAZYOWN_LOAD_PAYLOAD"] = lambda: {"rhost": "10.0.0.5"}
    tools.tools_bp._got_registered_once = False
    app.register_blueprint(tools.tools_bp)
    return app


@pytest.fixture
def client(app, monkeypatch):
    monkeypatch.setattr("lazyc2.security.auth.check_auth", lambda username, password: True)
    return app.test_client()


def _headers() -> dict[str, str]:
    return {"Authorization": f"Basic {base64.b64encode(b'operator:secret').decode()}"}


def test_blueprint_create_update_delete_flow(app, client):
    created = client.post(
        "/tools/create",
        data={"toolname": "recon", "command": "nmap {rhost}", "trigger": ["scan"], "active": "true"},
        headers=_headers(),
    )
    assert created.status_code == 302
    registry = ToolRegistry(app.config["LAZYOWN_TOOLS_DIR"])
    assert registry.get("recon")["command"] == "nmap 10.0.0.5"

    updated = client.post(
        "/tools/recon/update",
        data={"command": "nmap -sV {rhost}", "trigger": ["scan", "enum"], "active": "true"},
        headers=_headers(),
    )
    assert updated.status_code == 302
    assert registry.get("recon")["command"] == "nmap -sV 10.0.0.5"

    deleted = client.post("/tools/recon/delete", headers=_headers())
    assert deleted.status_code == 302
    assert registry.names() == []


def test_blueprint_rejects_unsafe_name_and_missing_tool(client):
    assert (
        client.post("/tools/create", data={"toolname": "../x", "command": "id"}, headers=_headers()).status_code == 400
    )
    assert client.post("/tools/ghost/delete", headers=_headers()).status_code == 404

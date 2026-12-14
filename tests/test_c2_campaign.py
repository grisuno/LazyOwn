"""C2 Campaign timeline API: routing, auth, SSE replay and confinement."""

from __future__ import annotations

import json

import pytest
from flask import Flask

from lazyc2.blueprints.campaign import campaign_bp
from modules.campaign_store import CampaignStore


class _Operator:
    is_authenticated = True


@pytest.fixture
def sessions(tmp_path):
    root = tmp_path / "sessions"
    (root / "db").mkdir(parents=True)
    return root


@pytest.fixture
def client(sessions, monkeypatch):
    import lazyc2.blueprints.session_auth as session_auth

    monkeypatch.setattr(session_auth, "current_user", _Operator())
    app = Flask(__name__)
    app.config.update(TESTING=True, SESSIONS_DIR=str(sessions))
    app.register_blueprint(campaign_bp)
    return app.test_client()


@pytest.fixture
def seeded(sessions):
    store = CampaignStore(sessions / "db" / "campaign.db")
    store.initialize()
    store.insert_events(
        [
            {
                "id": "a",
                "ts": 10.0,
                "source": "events.jsonl",
                "kind": "command",
                "host": "10.0.0.5",
                "task_id": "t0001",
            },
            {"id": "b", "ts": 20.0, "source": "lazy/traffic_t0001.jsonl", "kind": "bash", "host": "10.0.0.5"},
            {"id": "c", "ts": 30.0, "source": "lazy_changes.jsonl", "kind": "port_opened", "host": "10.0.0.6"},
        ]
    )
    store.insert_world_frames(
        [
            {
                "ts": 12.0,
                "ip": "10.0.0.5",
                "kind": "host_new",
                "port": 0,
                "after": {"state": "scanned"},
                "detected": 12.0,
            },
            {
                "ts": 13.0,
                "ip": "10.0.0.5",
                "kind": "port_opened",
                "port": 22,
                "after": {"service": "ssh"},
                "detected": 13.0,
            },
        ]
    )
    yield store
    store.close()


def test_new_routes_are_mounted(client):
    rules = {rule.rule for rule in client.application.url_map.iter_rules()}
    for route in (
        "/api/campaign/events",
        "/api/campaign/stream",
        "/api/campaign/status",
        "/api/campaign/index",
        "/api/campaign/oracle",
        "/api/campaign/diff",
        "/api/campaign/graph",
    ):
        assert route in rules


def test_events_filters_and_caps(client, seeded):
    data = client.get("/api/campaign/events?limit=2").get_json()
    assert [row["id"] for row in data["events"]] == ["a", "b"]
    assert data["next_seq"] == seeded.query(limit=2)[-1]["seq"]
    filtered = client.get("/api/campaign/events?host=10.0.0.5&kind=bash").get_json()
    assert [row["id"] for row in filtered["events"]] == ["b"]
    assert client.get("/api/campaign/events?limit=not-a-number").status_code == 200
    assert client.get("/api/campaign/events?from=15&to=25").get_json()["events"][0]["id"] == "b"


def test_stream_replays_and_closes(client, seeded):
    response = client.get("/api/campaign/stream?live=0&deadline=2")
    assert response.status_code == 200
    assert response.mimetype == "text/event-stream"
    body = response.get_data(as_text=True)
    assert body.count("event: event") == 3
    assert "id: " in body
    assert "data: " in body


def test_stream_rejects_when_disabled(client, seeded, monkeypatch):
    import modules.orchestrator_config as orchestrator_config

    monkeypatch.setattr(orchestrator_config, "campaign_config", lambda: {"enabled": False})
    assert client.get("/api/campaign/stream?live=0").status_code == 404


def test_index_manifest_and_missing(sessions, client):
    data = client.get("/api/campaign/index").get_json()
    assert data == {"version": 0, "artifacts": []}
    (sessions / "campaign_index.json").write_text(json.dumps({"version": 1, "artifacts": []}), encoding="utf-8")
    assert client.get("/api/campaign/index").get_json()["version"] == 1


def test_diff_and_graph_time_travel(client, seeded):
    frames = client.get("/api/campaign/diff?ts=12.5").get_json()["frames"]
    assert [frame["kind"] for frame in frames] == ["host_new"]
    graph = client.get("/api/campaign/graph?ts=20").get_json()
    ids = {node["id"] for node in graph["nodes"]}
    assert "host:10.0.0.5" in ids
    assert "svc:10.0.0.5:22" in ids
    assert graph["edges"][0]["to"] == "svc:10.0.0.5:22"
    early = client.get("/api/campaign/graph?ts=1").get_json()
    assert early == {"nodes": [], "edges": []}


def test_file_viewer_still_rejects_traversal(client, sessions):
    (sessions / "notes.txt").write_text("hello", encoding="utf-8")
    assert client.get("/api/campaign/file?path=../../etc/passwd").status_code == 403
    ok = client.get("/api/campaign/file?path=notes.txt")
    assert ok.status_code == 200
    assert ok.get_data(as_text=True) == "hello"


def test_unauthenticated_request_redirects(sessions, monkeypatch):
    import lazyc2.blueprints.session_auth as session_auth

    monkeypatch.setattr(session_auth, "current_user", type("_Anon", (), {"is_authenticated": False})())
    app = Flask(__name__)
    app.config.update(TESTING=True, SESSIONS_DIR=str(sessions))
    app.register_blueprint(campaign_bp)

    @app.route("/login", endpoint="auth.login")
    def login():
        return "login"

    response = app.test_client().get("/api/campaign/events")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


REPO_ROOT = __import__("pathlib").Path(__file__).resolve().parent.parent


def test_timeline_page_is_mounted(client):
    rules = {rule.rule for rule in client.application.url_map.iter_rules()}
    assert "/campaign/timeline" in rules


def test_timeline_assets_are_vendored_offline():
    template = (REPO_ROOT / "templates" / "campaign_timeline.html").read_text(encoding="utf-8")
    script = (REPO_ROOT / "static" / "js" / "campaign_timeline.js").read_text(encoding="utf-8")
    style = (REPO_ROOT / "static" / "css" / "campaign_timeline.css").read_text(encoding="utf-8")
    assert "campaign_timeline.js" in template
    assert "campaign_timeline.css" in template
    assert "vis-network-9.1.2.min.js" in template
    assert "http://" not in template and "https://" not in template
    assert "http://" not in script.replace("http://www.w3.org/2000/svg", "")
    assert "https://" not in script
    assert "innerHTML" not in script
    assert style.strip()


def test_timeline_javascript_parses():
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    script = REPO_ROOT / "static" / "js" / "campaign_timeline.js"
    result = subprocess.run([node, "--check", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_export_case_file(client, seeded):
    response = client.get("/api/campaign/export?format=json")
    assert response.status_code == 200
    assert "attachment" in response.headers["Content-Disposition"]
    payload = json.loads(response.get_data(as_text=True))
    assert len(payload["events"]) == 3
    assert payload["events"][0]["source"] == "events.jsonl"

    markdown = client.get("/api/campaign/export?format=md&host=10.0.0.5")
    assert markdown.status_code == 200
    assert markdown.mimetype == "text/markdown"
    body = markdown.get_data(as_text=True)
    assert "# Campaign case file" in body
    assert "10.0.0.5" in body
    assert "10.0.0.6" not in body

    assert client.get("/api/campaign/export?format=yaml").status_code == 400


def test_events_tail_returns_newest_in_order(client, seeded):
    data = client.get("/api/campaign/events?tail=1&limit=2").get_json()
    assert [row["id"] for row in data["events"]] == ["b", "c"]
    assert data["next_seq"] == seeded.query()[-1]["seq"]


def test_graph_colours_access_from_spine_events(client, seeded):
    seeded.insert_events(
        [
            {
                "id": "d",
                "ts": 15.0,
                "source": "outcomes.jsonl",
                "kind": "shell",
                "host": "10.0.0.5",
                "success": True,
                "title": "root shell",
            }
        ]
    )
    before = client.get("/api/campaign/graph?ts=14").get_json()
    host_before = next(node for node in before["nodes"] if node["id"] == "host:10.0.0.5")
    assert host_before["group"] != "owned"
    after = client.get("/api/campaign/graph?ts=16").get_json()
    host_after = next(node for node in after["nodes"] if node["id"] == "host:10.0.0.5")
    assert host_after["group"] == "owned"
    assert "owned" in host_after["title"]


def test_graph_ignores_failed_access(client, seeded):
    seeded.insert_events(
        [
            {
                "id": "e",
                "ts": 15.0,
                "source": "outcomes.jsonl",
                "kind": "shell",
                "host": "10.0.0.5",
                "success": False,
                "title": "failed",
            }
        ]
    )
    data = client.get("/api/campaign/graph?ts=16").get_json()
    host = next(node for node in data["nodes"] if node["id"] == "host:10.0.0.5")
    assert host["group"] != "owned"


def test_status_reports_sealed_sources(client, sessions):
    (sessions / "outcomes.jsonl.encrypted").write_bytes(b"ciphertext")
    data = client.get("/api/campaign/status").get_json()
    assert data["sealed_sources"] == 1
    assert data["store"]["events"] == 0
    assert data["tailer"]["running"] is False


def test_stream_resumes_from_last_event_id(client, seeded):
    response = client.get(
        "/api/campaign/stream?live=0&deadline=2",
        headers={"Last-Event-ID": "2"},
    )
    body = response.get_data(as_text=True)
    assert body.count("event: event") == 1
    assert "port_opened" in body


def test_timeline_offers_fast_speeds_and_narrator():
    template = (REPO_ROOT / "templates" / "campaign_timeline.html").read_text(encoding="utf-8")
    for speed in ("16", "32", "64"):
        assert f'value="{speed}"' in template
    assert 'id="ct-narrator"' in template
    assert 'id="ct-playhead-tip"' in template


def test_oracle_endpoint_reads_confined_weights(client, sessions):
    assert client.get("/api/campaign/oracle").get_json() == {"epsilon": None, "contexts": []}
    (sessions / "expert_qvalues.json").write_text(
        json.dumps({"recon:recon:medium": {"nmap": 2.5, "test": 1.0, "prior": "prior"}}),
        encoding="utf-8",
    )
    (sessions / "rl_epsilon.json").write_text(json.dumps({"epsilon": 0.05}), encoding="utf-8")
    data = client.get("/api/campaign/oracle").get_json()
    assert data["epsilon"] == 0.05
    assert data["contexts"][0]["actions"] == [["nmap", 2.5], ["test", 1.0]]

"""Unit tests for the graph/intel blueprint payload pipeline.

The pipeline is shared by six routes (intel, attack, world, bundles and
the loop graph), so its contract is tested once here: layout
sanitisation, per-stage degradation and payload composition.
"""

from __future__ import annotations

import pytest
from flask import Flask

from lazyc2.blueprints import graphs


@pytest.fixture
def app():
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SESSIONS_DIR"] = "/tmp/sessions"
    return app


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, "force"),
        ("", "force"),
        ("force2d", "force"),
        ("force3d", "force"),
        ("cluster", "cluster"),
        ("SPHERICAL", "spherical"),
        ("bogus", "force"),
    ],
)
def test_requested_layout_sanitised(app, raw, expected):
    with app.test_request_context("/api/intel_graph" + (f"?layout={raw}" if raw else "")):
        assert graphs._requested_layout() == expected


def test_stage_degrades_on_error():
    assert graphs._stage("x", lambda: 1 / 0, "fallback") == "fallback"
    assert graphs._stage("x", lambda: "ok", "fallback") == "ok"


def test_graph_payload_composes_all_stages(app, monkeypatch):
    import modules.intel_fusion as fusion

    monkeypatch.setattr(fusion, "assign_layout", lambda graph, layout: {**graph, "layout": layout})
    monkeypatch.setattr(fusion, "page_settings", lambda graph: {"theme": "dark"})
    monkeypatch.setattr(fusion, "build_analytics", lambda graph, intel: {"score": intel.get("score", 0)})

    summaries: list[tuple[dict, str]] = []

    def _summary(graph, sessions_dir):
        summaries.append((graph, sessions_dir))
        return {"score": 7}

    with app.test_request_context("/api/intel_graph?layout=radial"):
        payload = graphs._graph_payload(lambda sessions: {"nodes": ["n1"], "edges": [], "stats": {}}, _summary)

    assert payload["layout"] == "radial"
    assert payload["intel"] == {"score": 7}
    assert payload["settings"] == {"theme": "dark"}
    assert payload["analytics"] == {"score": 7}
    assert summaries and summaries[0][1] == "/tmp/sessions"


def test_graph_payload_without_summary(app, monkeypatch):
    import modules.intel_fusion as fusion

    monkeypatch.setattr(fusion, "assign_layout", lambda graph, layout: graph)
    monkeypatch.setattr(fusion, "page_settings", lambda graph: {})
    monkeypatch.setattr(fusion, "build_analytics", lambda graph, intel: {"intel": intel})

    with app.test_request_context("/api/world_graph"):
        payload = graphs._graph_payload(lambda sessions: {"nodes": [], "edges": [], "stats": {}}, None)

    assert "intel" not in payload
    assert payload["analytics"] == {"intel": {}}


def test_graph_payload_builder_failure_degrades(app, monkeypatch):
    import modules.intel_fusion as fusion

    monkeypatch.setattr(fusion, "assign_layout", lambda graph, layout: graph)
    monkeypatch.setattr(fusion, "page_settings", lambda graph: {})
    monkeypatch.setattr(fusion, "build_analytics", lambda graph, intel: {})

    def _boom(sessions):
        raise OSError("no sessions")

    with app.test_request_context("/api/intel_graph"):
        payload = graphs._graph_payload(_boom, None)

    assert payload["nodes"] == []
    assert payload["edges"] == []


def test_bundle_payload_composes(app, monkeypatch):
    import modules.intel_fusion as fusion

    monkeypatch.setattr(
        fusion, "build_bundle_payload", lambda graph: {"nodes": graph["nodes"], "groups": [], "edges": []}
    )
    monkeypatch.setattr(fusion, "bundle_settings", lambda graph: {"radius": 3})

    with app.test_request_context("/api/attack_bundle"):
        payload = graphs._bundle_payload(lambda sessions: {"nodes": ["a"], "edges": [], "stats": {}})

    assert payload["bundle"]["nodes"] == ["a"]
    assert payload["settings"] == {"radius": 3}

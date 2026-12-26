"""Management-plane passive discovery, guarded reuse and EDR extension."""

from __future__ import annotations

from types import SimpleNamespace

from modules import edr_detector, management_plane


class _Graph:
    def __init__(self):
        self._nodes = []
        self._seq = 0

    def add_node(self, kind, text, state="pending", priority=6, meta=None):
        self._seq += 1
        node = SimpleNamespace(node_id=self._seq, kind=kind, text=text, state=state, meta=dict(meta or {}))
        self._nodes.append(node)
        return node

    def list(self, kind=None, state=None):
        return [n for n in self._nodes if (kind is None or n.kind == kind) and (state is None or n.state == state)]


def _snapshot():
    return {
        "hosts": {
            "10.0.0.1": {
                "services": [
                    {"port": 80, "name": "http", "product": "nginx"},
                    {"port": 1514, "name": "wazuh-agent", "product": "Wazuh"},
                ],
                "notes": ["Velociraptor client installed"],
            },
            "10.0.0.2": {
                "services": [{"port": 8530, "name": "wsus", "product": "SCCM ConfigMgr"}],
                "cloud_metadata": {"mdm": "Microsoft Intune"},
            },
        }
    }


def test_detect_management_plane_from_services_and_snapshot():
    rows = management_plane.detect_from_services([{"name": "osqueryd", "product": "osquery"}])
    assert [row["tool"] for row in rows] == ["osquery"]
    snapshot_rows = management_plane.detect_from_snapshot(_snapshot())
    tools = {row["tool"] for row in snapshot_rows}
    assert {"velociraptor", "wazuh", "sccm", "intune"} <= tools
    assert all(row["host"] for row in snapshot_rows)


def test_build_fact_is_passive_verified_and_deduplicated(monkeypatch):
    monkeypatch.setattr(management_plane, "_config", lambda: {"enabled": True, "reuse": False, "priority": 8})
    graph = _Graph()
    text = management_plane.build_fact(graph, task_id="t1", snapshot=_snapshot())
    assert "management_plane" in text and "velociraptor" in text
    facts = graph.list("fact")
    assert len(facts) == 1
    meta = facts[0].meta
    assert meta["subtype"] == "management_plane"
    assert meta["verified"] is True and meta["evidence"]
    assert management_plane.verified_facts(graph)
    again = management_plane.build_fact(graph, task_id="t1", snapshot=_snapshot())
    assert again == text
    assert len(graph.list("fact")) == 1
    assert management_plane.plan_candidates(graph, "10.0.0.1") == []


def test_reuse_requires_config_fact_and_hard_approval_gate(monkeypatch):
    graph = _Graph()
    management_plane.build_fact(graph, task_id="t1", snapshot=_snapshot())
    monkeypatch.setattr(
        management_plane,
        "_config",
        lambda: {"enabled": True, "reuse": True, "priority": 9},
    )
    candidates = management_plane.plan_candidates(graph, "10.0.0.1")
    assert candidates
    first = candidates[0]
    assert first["requires_approval"] == "chain_approval"
    assert "reuse trusted management channel" in first["summary"]
    assert first["priority"] == 9
    assert management_plane.approval_gate_ready() is True
    monkeypatch.setattr(management_plane, "approval_gate_ready", lambda: False)
    assert management_plane.plan_candidates(graph, "10.0.0.1") == []


def test_unverified_fact_never_proposes_reuse(monkeypatch):
    graph = _Graph()
    graph.add_node(
        "fact",
        "management_plane: tools=velociraptor hosts=10.0.0.1",
        state="done",
        meta={"subtype": "management_plane", "tools": ["velociraptor"], "hosts": ["10.0.0.1"], "verified": False, "evidence": ""},
    )
    monkeypatch.setattr(management_plane, "_config", lambda: {"enabled": True, "reuse": True, "priority": 8})
    assert management_plane.plan_candidates(graph, "10.0.0.1") == []
    assert management_plane.verified_facts(graph) == []


def test_edr_detector_extension_flags_management_plane():
    profile = edr_detector.EDRProfile(
        processes=["vql.exe", "velociraptor.exe"],
        services=["wazuh-agent", "osqueryd"],
        drivers=[],
    )
    findings = edr_detector.EDRDetector._match_signatures(profile)
    products = [finding.product for finding in findings]
    assert any("Management plane:" in product for product in products)
    profile.detected = findings
    recommendations = edr_detector.EDRDetector._generate_recommendations(profile)
    assert any("management_plane" in item for item in recommendations)
    commands = edr_detector.EDRDetector.detect_remote_commands("wmi")
    assert any("Management" in item["name"] for item in commands)

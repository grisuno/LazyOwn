"""World-model graph projection and BloodHound fusion regression tests."""

from __future__ import annotations

import json
import sys
from pathlib import Path

_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(_ROOT))

from modules.attack_surface3d import build_attack_graph  # noqa: E402
from modules.intel_fusion import build_bundle_payload, build_intel_graph, node_id  # noqa: E402
from modules.world_graph import build_world_graph  # noqa: E402


def _bloodhound_world(tmp_path: Path) -> Path:
    """Minimal world model with one BloodHound collection and campaign noise."""
    user_title = json.dumps(
        {
            "name": "alice@redlab.local",
            "domain": "REDLAB.LOCAL",
            "distinguishedname": "CN=alice,CN=Users,DC=redlab,DC=local",
            "enabled": True,
        }
    )
    group_title = json.dumps(
        {
            "name": "Domain Admins@redlab.local",
            "domain": "REDLAB.LOCAL",
            "distinguishedname": "CN=Domain Admins,CN=Users,DC=redlab,DC=local",
            "highvalue": True,
        }
    )
    domain_title = json.dumps({"name": "REDLAB.LOCAL", "domain": "REDLAB.LOCAL"})
    computer_title = json.dumps(
        {
            "name": "WS01.REDLAB.LOCAL",
            "domain": "REDLAB.LOCAL",
            "os": "Windows Server 2022",
            "enabled": True,
        }
    )
    collection = {
        "source": "20261201_bloodhound.zip",
        "target": "10.0.0.5",
        "ingested_at": "2026-12-01T12:00:00+00:00",
        "nodes": [
            {"id": "S-1-DOM", "label": "REDLAB.LOCAL", "title": domain_title, "type": "domains"},
            {"id": "S-1-ALICE", "label": "alice@redlab.local", "title": user_title, "type": "users"},
            {"id": "S-1-DA", "label": "Domain Admins@redlab.local", "title": group_title, "type": "groups"},
            {"id": "S-1-WS01", "label": "WS01.REDLAB.LOCAL", "title": computer_title, "type": "computers"},
        ],
        "edges": [
            {"from": "S-1-DOM", "to": "S-1-ALICE", "label": "GenericAll", "origin": "ace"},
            {"from": "S-1-ALICE", "to": "S-1-DA", "label": "MemberOf", "origin": "primary_group"},
        ],
        "attack_vectors": {
            "privileged_accounts": [{"id": "S-1-DA", "label": "Domain Admins@redlab.local", "type": "Group"}],
            "dangerous_permissions": [
                {"from": "alice@redlab.local", "to": "REDLAB.LOCAL", "right": "GenericAll"}
            ],
            "potential_attack_paths": [{"path": "alice@redlab.local -> Domain Admins"}],
            "misconfigurations": [],
        },
    }
    world = {
        "phase": "enum",
        "target": "10.0.0.5",
        "hosts": {
            "10.0.0.5": {
                "ip": "10.0.0.5",
                "state": "scanned",
                "services": {"445": {"port": 445, "name": "microsoft-ds", "state": "open"}},
            }
        },
        "vulnerabilities": [],
        "credentials": [],
        "bloodhound": {"collections": {"abc123": collection}},
    }
    (tmp_path / "world_model.json").write_text(json.dumps(world))
    (tmp_path / "objectives.jsonl").write_text(json.dumps({"objective": "own 10.0.0.5"}) + "\n")
    lazy = tmp_path / "lazy"
    lazy.mkdir()
    (lazy / "tasks.json").write_text(
        json.dumps({"tasks": {"t0001": {"task_id": "t0001", "goal": "own 10.0.0.5", "status": "running"}}})
    )
    return tmp_path


def test_intel_graph_fuses_bloodhound_nodes_and_edges(tmp_path: Path) -> None:
    """BloodHound objects reach the intel graph with corrected ACE direction."""
    graph = build_intel_graph(_bloodhound_world(tmp_path))
    kinds = {node["kind"] for node in graph["nodes"] if node.get("type") == "file"}
    assert {"ad-domain", "ad-user", "ad-group", "ad-computer", "bh-collection"} <= kinds
    alice = node_id("ad-user", "S-1-ALICE")
    domain = node_id("ad-domain", "S-1-DOM")
    admin = node_id("ad-group", "S-1-DA")
    generic = next(e for e in graph["edges"] if e["type"] == "bloodhound:GenericAll")
    member = next(e for e in graph["edges"] if e["type"] == "bloodhound:MemberOf")
    assert (generic["source"], generic["target"]) == (alice, domain)
    assert (member["source"], member["target"]) == (alice, admin)
    assert graph["bloodhound"]["collections"] == 1
    assert graph["bloodhound"]["nodes"] == 4
    assert graph["bloodhound"]["edges"] == 2
    assert graph["bloodhound"]["privileged_accounts"] == 1
    assert graph["bloodhound"]["attack_paths"] == 1
    assert graph["stats"]["ad_nodes"] == 5


def test_attack_graph_inherits_bloodhound_and_bundles_its_edges(tmp_path: Path) -> None:
    """Attack graph and bundle view inherit the same AD projection."""
    graph = build_attack_graph(_bloodhound_world(tmp_path))
    kinds = {node["kind"] for node in graph["nodes"] if node.get("type") == "file"}
    assert {"ad-user", "ad-group", "bh-collection"} <= kinds
    assert graph["bloodhound"]["collections"] == 1
    assert any(e["type"] == "bloodhound:GenericAll" for e in graph["edges"])
    bundle = build_bundle_payload(graph)
    assert bundle["edges"]


def test_world_graph_excludes_campaign_noise_but_keeps_world_and_ad(tmp_path: Path) -> None:
    """The 3D world view drops tasks/objectives and keeps BloodHound."""
    graph = build_world_graph(_bloodhound_world(tmp_path))
    kinds = {node["kind"] for node in graph["nodes"] if node.get("type") == "file"}
    assert "task" not in kinds
    assert "objective" not in kinds
    assert {"ad-user", "ad-group", "bh-collection"} <= kinds
    assert graph["world"]["phase"] == "enum"
    assert graph["world"]["target"] == "10.0.0.5"
    assert graph["world"]["bloodhound_collections"] == 1
    assert graph["bloodhound"]["collections"] == 1


def test_world_route_and_menu_are_wired() -> None:
    """Flask serves /world3d and the explorer boots /api/world_graph."""
    source = (_ROOT / "lazyc2.py").read_text() + (_ROOT / "lazyc2" / "blueprints" / "graphs.py").read_text()
    for token in ('"/world3d"', '"/api/world_graph"', "world3d_view", "api_world_graph"):
        assert token in source, token
    base = (_ROOT / "templates" / "base.html").read_text()
    assert "world3d_view" in base and "WorldModel 3D" in base
    force = (_ROOT / "templates" / "attack3d.html").read_text()
    assert '"/api/world_graph?layout=force"' in force
    assert '"/api/attack_graph?layout=force"' in force
    assert "{{" not in force and "{#" not in force

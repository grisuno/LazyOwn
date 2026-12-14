"""Credentialed Windows BloodHound collection and world-model fusion."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

from modules.bloodhound_ingest import (
    ingest_bloodhound_zip,
    ingest_changed_bloodhound_zips,
    process_bloodhound_zip,
    snapshot_zip_state,
)
from modules.selection.base import SelectionContext
from modules.selection.bloodhound import BloodhoundSelector
from modules.world_model import WorldModel


def _write_bloodhound_zip(path: Path) -> Path:
    """Create a minimal legacy bloodhound-python collection."""
    users = {
        "data": [
            {
                "ObjectIdentifier": "S-1-USER",
                "Properties": {"name": "alice@example.local"},
                "PrimaryGroupSID": "S-1-DA",
                "Aces": [{"PrincipalSID": "S-1-ADMIN", "RightName": "GenericAll"}],
            },
            {
                "ObjectIdentifier": "S-1-ADMIN",
                "Properties": {"name": "admin@example.local"},
            },
        ]
    }
    groups = {
        "data": [
            {
                "ObjectIdentifier": "S-1-DA",
                "Properties": {"name": "Domain Admins"},
            }
        ]
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("20261201_users.json", json.dumps(users))
        archive.writestr("20261201_groups.json", json.dumps(groups))
    return path


def _context(**changes) -> SelectionContext:
    """Build a credentialed Windows selection context."""
    values = {
        "target": "10.0.0.8",
        "phase": "enum",
        "os_hint": "windows",
        "has_creds": True,
    }
    values.update(changes)
    return SelectionContext(**values)


def test_selector_requires_windows_and_credentials():
    """Only the requested Windows+creds state triggers collection."""
    selector = BloodhoundSelector()
    decision = selector.propose(_context())
    assert decision is not None
    assert decision.command == "bloodhound 10.0.0.8"
    assert decision.priority == 2
    assert decision.queue_priority == 11
    assert selector.propose(_context(has_creds=False)) is None
    assert selector.propose(_context(os_hint="linux")) is None
    assert selector.propose(_context(os_hint="")) is None


def test_selector_does_not_recollect_taken_verb():
    """Planner exclusions suppress duplicate collection in later rounds."""
    assert BloodhoundSelector().propose(_context(exclude=frozenset({"bloodhound 10.0.0.8"}))) is None
    assert BloodhoundSelector().propose(_context(exclude=frozenset({"bloodhound"}))) is None


def test_bloodhound_selector_is_in_default_cascade():
    """The shared auto_loop selector cascade exposes the new capability."""
    from modules.selection.registry import default_selectors, propose_next

    assert "bloodhound" in {selector.name for selector in default_selectors()}
    decision = propose_next(_context())
    assert decision is not None
    assert decision.command == "bloodhound 10.0.0.8"


def test_bloodhound_target_binds_shell_rhost_during_auto_loop():
    """The target argument activates the executor's temporary rhost binding."""
    from modules.auto_registry import auto_verb_target

    assert auto_verb_target("bloodhound 10.0.0.8") == "10.0.0.8"


def test_planner_prioritizes_bloodhound_before_initial_access(tmp_path, monkeypatch):
    """The high-wins worker queue receives the collection override."""
    import core.config as core_config
    import modules.lazy_loop as loop
    from modules.lazy_engine import LazyEngine
    from modules.loop import paths as loop_paths

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(
        core_config,
        "load_payload",
        lambda *args, **kwargs: {"os_id": "2", "start_user": "alice", "start_pass": "secret"},
    )
    monkeypatch.setattr(loop, "resolve_target", lambda *args, **kwargs: "10.0.0.8")
    engine = LazyEngine()
    task_id = engine.create_task("enumerate AD on 10.0.0.8")["task_id"]
    engine.ensure_target(task_id, "10.0.0.8", "loop target")
    planner = loop.Planner(
        task_id,
        engine.assets,
        loop.ExplorationGraph(task_id),
        loop.ActivityLog(task_id),
        engine.store,
    )
    monkeypatch.setattr(planner, "_record_selector_decision", lambda *args: None)
    candidates = planner._selector_candidates()
    assert candidates[0][0] == "run action: bloodhound 10.0.0.8"
    from modules.loop.vocabulary import MAX_PRIORITY

    assert candidates[0][3] > MAX_PRIORITY


def test_process_bloodhound_zip_preserves_c2_contract(tmp_path):
    """The extracted parser still returns nodes, edges, error and AD data."""
    artifact = _write_bloodhound_zip(tmp_path / "collection.zip")
    nodes, edges, error, ad_data = process_bloodhound_zip(artifact)
    assert error is None
    assert len(nodes) == 3
    assert len(edges) == 2
    assert {node["id"] for node in nodes} == {"S-1-USER", "S-1-ADMIN", "S-1-DA"}
    assert ad_data["potential_attack_paths"][0]["path"] == "alice@example.local -> Domain Admins"


def test_ingestion_fuses_raw_collection_and_graph_once(tmp_path):
    """ZIP data reaches the world model without duplicate graph edges."""
    artifact = _write_bloodhound_zip(tmp_path / "collection.zip")
    world = WorldModel(tmp_path / "world_model.json")
    first = ingest_bloodhound_zip(artifact, target="10.0.0.8", world=world)
    assert first["ok"] is True
    assert first["relations_added"] == 2
    assert first["already_ingested"] is False
    section = world.read_section("bloodhound")
    assert len(section["collections"]) == 1
    stored = section["collections"][first["sha256"]]
    assert stored["target"] == "10.0.0.8"
    assert len(stored["nodes"]) == 3
    assert len(world.graph_snapshot()["relations"]) == 2
    assert "BloodHound collection.zip" in world.get_host("10.0.0.8").notes[-1]

    second = ingest_bloodhound_zip(artifact, target="10.0.0.8", world=world)
    assert second["ok"] is True
    assert second["already_ingested"] is True
    assert len(world.graph_snapshot()["relations"]) == 2
    assert len(world.read_section("bloodhound")["collections"]) == 1

    reloaded = WorldModel(tmp_path / "world_model.json")
    third = ingest_bloodhound_zip(artifact, target="10.0.0.8", world=reloaded)
    assert third["already_ingested"] is True
    assert len(reloaded.graph_snapshot()["relations"]) == 2


def test_changed_zip_detection_only_ingests_new_artifacts(tmp_path):
    """Collector change detection ignores pre-existing unrelated ZIP files."""
    old = _write_bloodhound_zip(tmp_path / "old.zip")
    before = snapshot_zip_state(tmp_path)
    new = _write_bloodhound_zip(tmp_path / "new.zip")
    world = WorldModel(tmp_path / "world_model.json")
    results = ingest_changed_bloodhound_zips(before, tmp_path, target="10.0.0.8", world=world)
    assert len(results) == 1
    assert results[0]["path"] == str(new)
    assert results[0]["ok"] is True
    assert old.exists()


def test_invalid_zip_returns_error_without_world_model_writes(tmp_path):
    """A malformed artifact fails soft and does not create a collection."""
    artifact = tmp_path / "broken.zip"
    artifact.write_bytes(b"not a zip")
    world = WorldModel(tmp_path / "world_model.json")
    result = ingest_bloodhound_zip(artifact, world=world)
    assert result["ok"] is False
    assert "Invalid or corrupted ZIP" in result["error"]
    assert world.read_section("bloodhound") is None


def test_bloodhound_command_ingests_generated_zip(tmp_path, monkeypatch):
    """The real verb hook collects, detects and fuses its resulting ZIP."""
    from cli.commands import scan

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "credentials.txt").write_text("alice:secret\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scan, "check_rhost", lambda value: True)
    monkeypatch.setattr("modules.world_model._DEFAULT_PATH", tmp_path / "world_model.json")

    def _cmd(command):
        _write_bloodhound_zip(sessions / "20261201_bloodhound.zip")

    shell = SimpleNamespace(
        params={"rhost": "10.0.0.8", "domain": "example.local", "subdomain": "dc01", "url": ""},
        ask=lambda prompt, default="": default,
        cmd=_cmd,
        logcsv=lambda line: None,
    )
    scan.ScanMigratedCommandSet.do_bloodhound(shell, "")

    import modules.world_model as world_module

    stored = world_module.read_state_dict(tmp_path / "world_model.json")
    assert len(stored["bloodhound"]["collections"]) == 1
    assert len(stored["network_graph"]["relations"]) == 2
    assert "10.0.0.8" in stored["hosts"]


def test_c2_upload_route_fuses_through_shared_ingestor():
    """The existing C2 ZIP route shares rather than duplicates fusion logic."""
    source = (Path(__file__).resolve().parents[1] / "lazyc2.py").read_text(encoding="utf-8")
    assert "return _process_bloodhound_zip(zip_filepath)" in source
    assert "fusion = _merge_bloodhound_data(" in source


def test_find_golden_paths_walks_membership_chains():
    """The BFS returns the fewest-hop route from a principal to Domain Admins."""
    from modules.bloodhound_ingest import find_golden_paths

    nodes = [
        {"id": "S-1-USER", "label": "alice@example.local", "type": "user"},
        {"id": "S-1-HELPDESK", "label": "Helpdesk", "type": "group"},
        {"id": "S-1-DA", "label": "Domain Admins@example.local", "type": "group"},
    ]
    edges = [
        {"from": "S-1-USER", "to": "S-1-HELPDESK", "label": "MemberOf", "origin": "primary_group"},
        {"from": "S-1-DA", "to": "S-1-HELPDESK", "label": "AddMember", "origin": "ace"},
    ]
    paths = find_golden_paths(nodes, edges)
    assert paths, "expected a path alice -> Helpdesk -> DA"
    shortest = paths[0]
    assert shortest["entry"]["label"] == "alice@example.local"
    assert shortest["hops"] == 2
    assert shortest["labels"] == ["MemberOf", "AddMember"]


def test_find_golden_paths_empty_without_high_value_targets():
    """A collection without an admin group yields no paths."""
    from modules.bloodhound_ingest import find_golden_paths

    nodes = [{"id": "S-1", "label": "a@example.local", "type": "user"}]
    assert find_golden_paths(nodes, []) == []


def test_attack_vectors_include_roast_candidates():
    """Kerberoastable and AS-REP-roastable users become explicit vectors."""
    from modules.bloodhound_ingest import extract_attack_vectors

    nodes = [
        {
            "id": "S-1-SPN",
            "label": "svc_sql@example.local",
            "type": "users",
            "title": json.dumps({"enabled": True, "hasspn": True, "dontreqpreauth": False}),
        },
        {
            "id": "S-1-ASREP",
            "label": "legacy@example.local",
            "type": "users",
            "title": json.dumps({"enabled": True, "hasspn": False, "dontreqpreauth": True}),
        },
        {
            "id": "S-1-KRB",
            "label": "krbtgt@example.local",
            "type": "users",
            "title": json.dumps({"enabled": False, "hasspn": True, "dontreqpreauth": False}),
        },
    ]
    ad_data = extract_attack_vectors(nodes, [])
    methods = {(row["label"], row["method"]) for row in ad_data["roast_candidates"]}
    assert ("svc_sql@example.local", "kerberoast") in methods
    assert ("legacy@example.local", "asreproast") in methods
    assert all(row["label"] != "krbtgt@example.local" for row in ad_data["roast_candidates"])


def test_golden_paths_skip_non_abusable_edges():
    from modules.bloodhound_ingest import find_golden_paths

    nodes = [
        {"id": "g1", "label": "DOMAIN ADMINS@CORP", "type": "group"},
        {"id": "u1", "label": "alice@corp", "type": "user"},
        {"id": "c1", "label": "SQL01.corp", "type": "computer"},
    ]
    edges = [
        {"label": "Contains", "from": "g1", "to": "u1"},
        {"label": "GenericAll", "from": "g1", "to": "c1"},
    ]
    paths = find_golden_paths(nodes, edges)
    entries = [p["entry"]["id"] for p in paths]
    assert "u1" not in entries
    assert "c1" in entries

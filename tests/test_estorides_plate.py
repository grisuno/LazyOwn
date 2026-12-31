"""Estorides plate pivot -> LazyOwn graph + world model feedback."""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from modules.estorides_importer import (  # noqa: E402
    entities_as_lazyown_document,
    parse_pivot_document,
    run_estorides_pivot,
)
from modules.surface_ops import write_world_model_intel  # noqa: E402

EVENTS = {
    "query": "BBBB11",
    "query_type": "plate",
    "events": [
        {"type": "entity", "from": {"type": "plate", "value": "BBBB11"},
         "entity": {"type": "person", "value": "Juan Pérez", "source": "boostr_vehicle"},
         "pivoted": True},
        {"type": "entity", "from": {"type": "person", "value": "Juan Pérez"},
         "entity": {"type": "email", "value": "juan@example.com", "source": "search"},
         "pivoted": True},
        {"type": "entity", "from": {"type": "person", "value": "Juan Pérez"},
         "entity": {"type": "phone_e164", "value": "+56912345678", "source": "search"},
         "pivoted": True},
        {"type": "entity", "from": {"type": "plate", "value": "BBBB11"},
         "entity": {"type": "person", "value": "juan pérez", "source": "other"},
         "pivoted": False},
    ],
}


def test_parse_pivot_document_deduplicates_and_links() -> None:
    entities, links = parse_pivot_document(EVENTS)
    by_type = {e.entity_type: e for e in entities}
    assert set(by_type) == {"person", "email", "phone_e164"}
    assert set(by_type["person"].sources) == {"boostr_vehicle", "other"}
    assert all(link["relation"] == "pivot_from" for link in links)
    assert any(link["target_value"] == "juan@example.com" for link in links)


def test_entities_project_into_lazyown_vocabulary() -> None:
    entities, links = parse_pivot_document(EVENTS)
    doc = entities_as_lazyown_document(entities, links)
    kinds = {n["kind"] for n in doc["nodes"]}
    assert {"person", "email", "phone"} <= kinds
    assert any(n["kind"] == "vehicle" for n in entities_as_lazyown_document(
        parse_pivot_document({"events": [{"type": "entity", "entity": {
            "type": "plate", "value": "BBBB11", "source": "x"}}]})[0])["nodes"])


def test_world_model_intel_merges_and_survives_reload(tmp_path: Path) -> None:
    from modules.world_model import WorldModel, read_state_dict

    doc = entities_as_lazyown_document(*parse_pivot_document(EVENTS))
    doc["nodes"].append({"kind": "vehicle", "etype": "plate", "value": "BBBB11",
                         "label": "BBBB11", "sources": ["patenteschile_vehicle"], "attrs": {}})
    stats = write_world_model_intel(doc, tmp_path)
    assert stats["entities_added"] >= 4 and stats["edges"] >= 2
    again = write_world_model_intel(doc, tmp_path)
    assert again["entities_added"] == 0
    raw = read_state_dict(tmp_path / "world_model.json")
    assert "osint" in raw and any(e["kind"] == "vehicle" for e in raw["osint"]["entities"])
    wm = WorldModel(tmp_path / "world_model.json")
    assert wm.read_section("osint")["entities"]
    wm.add_note("10.0.0.1", "note")
    raw2 = read_state_dict(tmp_path / "world_model.json")
    assert "osint" in raw2


def test_run_estorides_pivot_uses_argument_list(tmp_path: Path) -> None:
    cli = tmp_path / "estorides_cli.py"
    cli.write_text(
        "import json, sys\n"
        "out = sys.argv[sys.argv.index('--out-json') + 1]\n"
        "json.dump({'query': sys.argv[2], 'events': []}, open(out, 'w'))\n",
        encoding="utf-8",
    )
    out = tmp_path / "pivot.json"
    doc = run_estorides_pivot("BBBB11", out_json=str(out), cli_path=tmp_path)
    assert doc == {"query": "BBBB11", "events": []}


def test_merge_export_file_dedupes_nodes_and_edges(tmp_path: Path) -> None:
    from modules.estorides_fusion import merge_export_file

    doc = entities_as_lazyown_document(*parse_pivot_document(EVENTS))
    path = merge_export_file(doc, tmp_path)
    assert path is not None and path.name == "estorides_lazyown.json"
    first = json.loads(path.read_text())
    assert len(first["nodes"]) == 3 and len(first["edges"]) == 3
    again = merge_export_file(doc, tmp_path)
    second = json.loads(again.read_text())
    assert len(second["nodes"]) == 3 and len(second["edges"]) == 3


def _write_config(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def test_bridge_default_paths_honour_sessions_dir(tmp_path: Path, monkeypatch) -> None:
    from modules.estorides_importer import EstoridesToLazyOwnBridge

    root = tmp_path / "isolated-sessions"
    monkeypatch.setenv("LAZYOWN_SESSIONS_DIR", str(root))
    bridge = EstoridesToLazyOwnBridge()
    assert bridge.db_path == str(root / "db" / "lazyown.db")
    assert bridge.config_path == str(root / "payload.json")


def test_import_entities_defaults_to_no_scope_change(tmp_path: Path) -> None:
    from modules.estorides_importer import EstoridesEntity, EstoridesToLazyOwnBridge

    cfg = _write_config(tmp_path / "payload.json", {"scope": ["10.0.0.0/24"]})
    bridge = EstoridesToLazyOwnBridge(db_path=tmp_path / "lazyown.db", config_path=cfg)
    result = bridge.import_entities(
        [EstoridesEntity(entity_type="ipv4", value="10.0.0.9")],
        add_to_db=False,
    )
    assert result.scope_entries_added == 0
    assert json.loads(cfg.read_text(encoding="utf-8"))["scope"] == ["10.0.0.0/24"]


def test_approved_scope_import_filters_types_and_denylist(tmp_path: Path) -> None:
    from modules.estorides_importer import EstoridesEntity, EstoridesToLazyOwnBridge

    cfg = _write_config(
        tmp_path / "payload.json",
        {"scope": ["10.0.0.0/24"], "scope_deny": ["192.168.1.5"]},
    )
    bridge = EstoridesToLazyOwnBridge(db_path=tmp_path / "lazyown.db", config_path=cfg)
    entities = [
        EstoridesEntity(entity_type="ipv4", value="192.168.1.10"),
        EstoridesEntity(entity_type="domain", value="example.com"),
        EstoridesEntity(entity_type="ipv4", value="192.168.1.5"),
        EstoridesEntity(entity_type="url", value="https://evil.example/admin"),
        EstoridesEntity(entity_type="asn", value="AS64500"),
        EstoridesEntity(entity_type="domain", value="not a host"),
    ]
    result = bridge.import_entities(entities, add_to_scope=True, add_to_db=False)
    assert result.errors == []
    assert result.scope_entries_added == 2
    scope = json.loads(cfg.read_text(encoding="utf-8"))["scope"]
    assert "192.168.1.10" in scope and "example.com" in scope
    assert "192.168.1.5" not in scope
    assert "https://evil.example/admin" not in scope
    assert "AS64500" not in scope


def test_signed_scope_is_resigned_on_approved_import(tmp_path: Path, monkeypatch) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from core.signed_scope import public_key_bytes, sign_scope, verify_scope
    from modules.estorides_importer import EstoridesEntity, EstoridesToLazyOwnBridge

    key = Ed25519PrivateKey.generate()
    raw_private = key.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    expected_public = public_key_bytes(key)
    document = sign_scope(
        {"scope": ["10.0.0.0/24"], "scope_enforcement": "enforce"},
        key,
    )
    cfg = _write_config(
        tmp_path / "payload.json",
        {
            "scope": ["10.0.0.0/24"],
            "scope_public_key": base64.b64encode(expected_public).decode("ascii"),
            "signed_scope": document,
        },
    )
    monkeypatch.setenv("LAZYOWN_SCOPE_PRIVATE_KEY", base64.b64encode(raw_private).decode("ascii"))
    bridge = EstoridesToLazyOwnBridge(db_path=tmp_path / "lazyown.db", config_path=cfg)
    result = bridge.import_entities(
        [EstoridesEntity(entity_type="ipv4", value="10.0.0.7")],
        add_to_scope=True,
        add_to_db=False,
    )
    assert result.errors == []
    stored = json.loads(cfg.read_text(encoding="utf-8"))
    verified = verify_scope(stored["signed_scope"], expected_public)
    assert verified is not None
    assert "10.0.0.7" in verified["scope"]
    assert "10.0.0.0/24" in verified["scope"]


def test_signed_scope_without_signing_key_refuses_update(tmp_path: Path, monkeypatch) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from core.signed_scope import sign_scope
    from modules.estorides_importer import EstoridesEntity, EstoridesToLazyOwnBridge

    monkeypatch.delenv("LAZYOWN_SCOPE_PRIVATE_KEY", raising=False)
    key = Ed25519PrivateKey.generate()
    document = sign_scope({"scope": ["10.0.0.0/24"], "scope_enforcement": "enforce"}, key)
    cfg = _write_config(
        tmp_path / "payload.json",
        {"scope": ["10.0.0.0/24"], "signed_scope": document},
    )
    bridge = EstoridesToLazyOwnBridge(db_path=tmp_path / "lazyown.db", config_path=cfg)
    result = bridge.import_entities(
        [EstoridesEntity(entity_type="ipv4", value="10.0.0.7")],
        add_to_scope=True,
        add_to_db=False,
    )
    assert result.errors and "signing key" in result.errors[0]
    assert json.loads(cfg.read_text(encoding="utf-8"))["signed_scope"] == document

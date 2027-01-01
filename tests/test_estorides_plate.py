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
    EstoridesEntity,
    ScopeApproval,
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
    result = bridge.import_entities(
        entities,
        add_to_scope=True,
        add_to_db=False,
        scope_approval=ScopeApproval("alice", "authorized discovery follow-up"),
    )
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
        [EstoridesEntity(entity_type="ipv4", value="10.1.0.7")],
        add_to_scope=True,
        add_to_db=False,
        scope_approval=ScopeApproval("alice", "authorized discovery follow-up"),
    )
    assert result.errors == []
    stored = json.loads(cfg.read_text(encoding="utf-8"))
    verified = verify_scope(stored["signed_scope"], expected_public)
    assert verified is not None
    assert verified["version"] == 2
    assert "10.1.0.7" in verified["scope"]
    assert "10.0.0.0/24" in verified["scope"]
    assert verify_scope(document, expected_public) is None
    second = bridge.import_entities(
        [EstoridesEntity(entity_type="ipv4", value="10.1.0.8")],
        add_to_scope=True,
        add_to_db=False,
        scope_approval=ScopeApproval("alice", "second authorized addition"),
    )
    assert second.errors == []
    assert json.loads(cfg.read_text(encoding="utf-8"))["signed_scope"]["payload"]["version"] == 3


def test_signed_scope_without_signing_key_refuses_update(tmp_path: Path, monkeypatch) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from core.signed_scope import public_key_bytes, sign_scope
    from modules.estorides_importer import EstoridesToLazyOwnBridge

    monkeypatch.delenv("LAZYOWN_SCOPE_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("LAZYOWN_SCOPE_PRIVATE_KEY_FILE", raising=False)
    key = Ed25519PrivateKey.generate()
    document = sign_scope({"scope": ["10.0.0.0/24"], "scope_enforcement": "enforce"}, key)
    cfg = _write_config(
        tmp_path / "payload.json",
        {
            "scope": ["10.0.0.0/24"],
            "scope_public_key": base64.b64encode(public_key_bytes(private_key=key)).decode("ascii"),
            "signed_scope": document,
        },
    )
    bridge = EstoridesToLazyOwnBridge(db_path=tmp_path / "lazyown.db", config_path=cfg)
    result = bridge.import_entities(
        [EstoridesEntity(entity_type="ipv4", value="10.1.0.7")],
        add_to_scope=True,
        add_to_db=False,
        scope_approval=ScopeApproval("alice", "authorized discovery follow-up"),
    )
    assert result.errors and "signing key" in result.errors[0]
    assert json.loads(cfg.read_text(encoding="utf-8"))["signed_scope"] == document


def test_scope_expansion_requires_verified_approval_record(tmp_path: Path) -> None:
    from modules.estorides_importer import EstoridesToLazyOwnBridge

    cfg = _write_config(tmp_path / "payload.json", {"scope": ["10.0.0.0/24"]})
    bridge = EstoridesToLazyOwnBridge(db_path=tmp_path / "lazyown.db", config_path=cfg)
    result = bridge.import_entities(
        [EstoridesEntity(entity_type="ipv4", value="10.0.0.9")],
        add_to_scope=True,
        add_to_db=False,
    )
    assert result.errors and "approval" in result.errors[0]
    assert result.scope_entries_added == 0
    assert json.loads(cfg.read_text(encoding="utf-8"))["scope"] == ["10.0.0.0/24"]
    bad = bridge.import_entities(
        [EstoridesEntity(entity_type="ipv4", value="10.0.0.9")],
        add_to_scope=True,
        add_to_db=False,
        scope_approval=ScopeApproval("unknown", "no"),
    )
    assert bad.errors


def test_scope_expansion_audited_intent_result_with_literal_additions(
    tmp_path: Path, monkeypatch
) -> None:
    from modules import loop_audit
    from modules.estorides_importer import EstoridesToLazyOwnBridge

    monkeypatch.setattr(loop_audit, "AUDIT_DIR", tmp_path / "audit")
    monkeypatch.setattr(loop_audit, "SESSIONS_DIR", tmp_path)
    cfg = _write_config(tmp_path / "payload.json", {"scope": ["10.0.0.0/24"]})
    bridge = EstoridesToLazyOwnBridge(db_path=tmp_path / "lazyown.db", config_path=cfg)
    result = bridge.import_entities(
        [
            EstoridesEntity(entity_type="ipv4", value="10.1.0.7"),
            EstoridesEntity(entity_type="domain", value="example.com"),
            EstoridesEntity(entity_type="url", value="https://ignored.example/x"),
        ],
        add_to_scope=True,
        add_to_db=False,
        scope_approval=ScopeApproval("alice", "ticket CHG-42"),
    )
    assert result.errors == []
    assert result.scope_additions == ["10.1.0.7", "example.com"]
    rows = [
        json.loads(line)
        for line in loop_audit.audit_path("estorides").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [row["phase"] for row in rows] == ["intent", "result"]
    assert all(row["principal"] == "alice" and row["reason"] == "ticket CHG-42" for row in rows)
    assert all(row["additions"] == ["10.1.0.7", "example.com"] for row in rows)
    assert loop_audit.LoopAudit("estorides").verify_chain_report()["ok"] is True


def test_scope_audit_failure_blocks_scope_write(tmp_path: Path, monkeypatch) -> None:
    from modules import loop_audit
    from modules.estorides_importer import EstoridesToLazyOwnBridge

    cfg = _write_config(tmp_path / "payload.json", {"scope": ["10.0.0.0/24"]})
    monkeypatch.setattr(loop_audit.LoopAudit, "record", lambda self, *a, **k: None)
    bridge = EstoridesToLazyOwnBridge(db_path=tmp_path / "lazyown.db", config_path=cfg)
    result = bridge.import_entities(
        [EstoridesEntity(entity_type="ipv4", value="10.1.0.9")],
        add_to_scope=True,
        add_to_db=False,
        scope_approval=ScopeApproval("alice", "ticket"),
    )
    assert result.errors and "audit" in result.errors[0]
    assert json.loads(cfg.read_text(encoding="utf-8"))["scope"] == ["10.0.0.0/24"]


def test_scope_rejects_cidr_masquerading_as_declared_host_type(tmp_path: Path) -> None:
    from modules.estorides_importer import EstoridesToLazyOwnBridge

    cfg = _write_config(tmp_path / "payload.json", {"scope": []})
    bridge = EstoridesToLazyOwnBridge(db_path=tmp_path / "lazyown.db", config_path=cfg)
    entities = [
        EstoridesEntity(entity_type="ipv4", value="0.0.0.0/0"),
        EstoridesEntity(entity_type="ipv4", value="10.0.0.5/32"),
        EstoridesEntity(entity_type="ipv6", value="2001:db8::1/64"),
        EstoridesEntity(entity_type="domain", value="example.com/24"),
        EstoridesEntity(entity_type="domain", value="0.0.0.0"),
        EstoridesEntity(entity_type="ipv4", value="10.0.0.7"),
        EstoridesEntity(entity_type="ipv4", value="10.0.0.7"),
    ]
    assert bridge.preview_scope_additions(entities) == ["10.0.0.7"]
    result = bridge.import_entities(
        entities,
        add_to_scope=True,
        add_to_db=False,
        scope_approval=ScopeApproval("alice", "ticket"),
    )
    assert result.scope_entries_added == 1
    assert json.loads(cfg.read_text(encoding="utf-8"))["scope"] == ["10.0.0.7"]


def test_scope_dedupe_uses_coverage_not_string_equality(tmp_path: Path) -> None:
    from modules.estorides_importer import EstoridesToLazyOwnBridge

    cfg = _write_config(tmp_path / "payload.json", {"scope": ["10.0.0.0/24", "example.com"]})
    bridge = EstoridesToLazyOwnBridge(db_path=tmp_path / "lazyown.db", config_path=cfg)
    entities = [
        EstoridesEntity(entity_type="ipv4", value="10.0.0.7"),
        EstoridesEntity(entity_type="domain", value="sub.example.com"),
    ]
    assert bridge.preview_scope_additions(entities) == []
    result = bridge.import_entities(
        entities,
        add_to_scope=True,
        add_to_db=False,
        scope_approval=ScopeApproval("alice", "ticket"),
    )
    assert result.errors == [] and result.scope_entries_added == 0


def test_scope_signing_key_must_not_live_in_payload(tmp_path: Path, monkeypatch) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from core.signed_scope import public_key_bytes, sign_scope
    from modules.estorides_importer import EstoridesToLazyOwnBridge

    key = Ed25519PrivateKey.generate()
    raw_private = key.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    monkeypatch.setenv("LAZYOWN_SCOPE_PRIVATE_KEY", base64.b64encode(raw_private).decode("ascii"))
    document = sign_scope({"scope": ["10.0.0.0/24"], "scope_enforcement": "enforce"}, key)
    cfg = _write_config(
        tmp_path / "payload.json",
        {
            "scope": ["10.0.0.0/24"],
            "scope_public_key": base64.b64encode(public_key_bytes(private_key=key)).decode("ascii"),
            "scope_signing_key": base64.b64encode(raw_private).decode("ascii"),
            "signed_scope": document,
        },
    )
    bridge = EstoridesToLazyOwnBridge(db_path=tmp_path / "lazyown.db", config_path=cfg)
    result = bridge.import_entities(
        [EstoridesEntity(entity_type="ipv4", value="10.1.0.7")],
        add_to_scope=True,
        add_to_db=False,
        scope_approval=ScopeApproval("alice", "ticket"),
    )
    assert result.errors and "scope_signing_key" in result.errors[0]
    stored = json.loads(cfg.read_text(encoding="utf-8"))
    assert stored["scope"] == ["10.0.0.0/24"]


def test_scope_expansion_requires_pin_and_reads_key_from_external_file(
    tmp_path: Path, monkeypatch
) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from core.signed_scope import public_key_bytes, sign_scope
    from modules.estorides_importer import EstoridesToLazyOwnBridge

    key = Ed25519PrivateKey.generate()
    raw_private = key.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    document = sign_scope({"scope": ["10.0.0.0/24"], "scope_enforcement": "enforce"}, key)
    no_pin = _write_config(tmp_path / "no-pin.json", {"scope": ["10.0.0.0/24"], "signed_scope": document})
    bridge = EstoridesToLazyOwnBridge(db_path=tmp_path / "lazyown.db", config_path=no_pin)
    refused = bridge.import_entities(
        [EstoridesEntity(entity_type="ipv4", value="10.1.0.7")],
        add_to_scope=True,
        add_to_db=False,
        scope_approval=ScopeApproval("alice", "ticket"),
    )
    assert refused.errors and "pin" in refused.errors[0]
    key_file = tmp_path / "scope.key"
    key_file.write_text(base64.b64encode(raw_private).decode("ascii"), encoding="utf-8")
    monkeypatch.delenv("LAZYOWN_SCOPE_PRIVATE_KEY", raising=False)
    monkeypatch.setenv("LAZYOWN_SCOPE_PRIVATE_KEY_FILE", str(key_file))
    pinned = _write_config(
        tmp_path / "pinned.json",
        {
            "scope": ["10.0.0.0/24"],
            "scope_public_key": base64.b64encode(public_key_bytes(private_key=key)).decode("ascii"),
            "signed_scope": document,
        },
    )
    ok = EstoridesToLazyOwnBridge(db_path=tmp_path / "lazyown.db", config_path=pinned).import_entities(
        [EstoridesEntity(entity_type="ipv4", value="10.1.0.7")],
        add_to_scope=True,
        add_to_db=False,
        scope_approval=ScopeApproval("alice", "ticket"),
    )
    assert ok.errors == [] and ok.scope_entries_added == 1


def test_cli_scope_confirmation_shows_real_additions_and_blocks_headless_yes(
    monkeypatch, capsys
) -> None:
    import modules.cli_auth as cli_auth
    from cli.commands.estorides import EstoridesCommandSet

    class _Bridge:
        def preview_scope_additions(self, _entities):
            return ["10.0.0.7", "example.com"]

    cs = EstoridesCommandSet()
    mode = {"headless": True}
    monkeypatch.setattr(type(cs), "headless", property(lambda self: mode["headless"]))
    assert cs._confirm_scope_expansion(
        _Bridge(), [], want_scope=True, pre_approved=True, reason="ticket"
    ) is None
    assert "--yes is disabled" in capsys.readouterr().out

    mode["headless"] = False
    prompts: list[str] = []

    def _ask(self, label, default=""):
        prompts.append(label)
        return "y"

    monkeypatch.setattr(type(cs), "ask", _ask)
    monkeypatch.setattr(cli_auth, "get_current_operator", lambda: "alice")
    approval = cs._confirm_scope_expansion(
        _Bridge(), [], want_scope=True, pre_approved=False, reason="ticket CHG-9"
    )
    assert approval is not None
    assert approval.principal == "alice" and approval.reason == "ticket CHG-9"
    output = capsys.readouterr().out
    assert "10.0.0.7" in output and "example.com" in output
    assert prompts and "2 validated scope entries" in prompts[0]

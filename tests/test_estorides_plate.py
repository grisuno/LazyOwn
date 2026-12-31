"""Estorides plate pivot -> LazyOwn graph + world model feedback."""

from __future__ import annotations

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

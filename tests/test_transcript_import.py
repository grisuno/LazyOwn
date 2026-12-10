import json

from modules import transcript_import


def _write_transcript(path, rows):
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")


def _write_map(path, mapping):
    lines = ["verbs:"] + [f"  {tool}: {verb}" for tool, verb in mapping.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_to_loop_rows_maps_and_skips():
    rows = [
        {"tool": "scan", "args": "-sV 10.0.0.5", "output": "22/tcp open", "ts": 1},
        {"tool": "unknown", "args": "x", "output": "y", "ts": 2},
        {"tool": "scan", "args": "-p 80 10.0.0.5", "output": "", "ts": 3},
    ]
    traffic, graph, stats = transcript_import.to_loop_rows(rows, {"scan": "nmap"})
    assert len(traffic) == 1
    assert traffic[0]["command"] == "nmap -sV 10.0.0.5"
    assert traffic[0]["meta"]["intent"] == 2
    assert len(graph["nodes"]) == 3
    assert graph["edges"][-1]["kind"] == "yields"
    assert stats == {"mapped": 1, "skipped_unknown": 1, "skipped_empty": 1}


def test_import_transcript_writes_disabled_chain(tmp_path):
    transcript = tmp_path / "transcript.jsonl"
    _write_transcript(
        transcript,
        [{"tool": "scan", "args": "-sV 10.0.0.5", "output": "22/tcp open ssh", "ts": 1}],
    )
    verb_map = tmp_path / "verbs.yaml"
    _write_map(verb_map, {"scan": "nmap"})
    out = tmp_path / "chains"
    summary = transcript_import.import_transcript(transcript, verb_map, out)
    assert summary["steps"] == 1
    assert summary["written"] is True, summary
    written = list(out.glob("*.yaml"))
    assert written
    assert "enabled: false" in written[0].read_text(encoding="utf-8")


def test_import_transcript_without_steps(tmp_path):
    transcript = tmp_path / "transcript.jsonl"
    _write_transcript(transcript, [{"tool": "unknown", "output": "x"}])
    verb_map = tmp_path / "verbs.yaml"
    _write_map(verb_map, {})
    summary = transcript_import.import_transcript(transcript, verb_map, tmp_path / "chains")
    assert summary["steps"] == 0
    assert summary["written"] is False
    assert summary["errors"] == ["no mapped steps"]

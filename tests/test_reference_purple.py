import json

from modules import defense_eval, reference_corpus


def _corpus(tmp_path):
    root = tmp_path / "corpus"
    (root / "raw").mkdir(parents=True)
    (root / "mappings").mkdir()
    (root / "labels").mkdir()
    (root / "mappings" / "sensors.yaml").write_text("sensors:\n  endpoint: endpoint\n", encoding="utf-8")
    (root / "labels" / "windows.yaml").write_text(
        "windows:\n  - start: 100\n    end: 200\n    techniques: [T1001]\n    confidence: 0.8\n",
        encoding="utf-8",
    )
    rows = [
        {"ts": 120, "host": {"name": "h1"}, "event": {"dataset": "endpoint"}, "rule": {"name": "r"}},
        {"ts": 300, "host": {"name": "h2"}, "event": {"dataset": "endpoint"}, "rule": {"name": "r"}},
    ]
    (root / "raw" / "e.ndjson").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    reference_corpus.ingest(root)
    return root


def test_export_window_attack_and_baseline(tmp_path):
    root = _corpus(tmp_path)
    attack = tmp_path / "attack.jsonl"
    baseline = tmp_path / "baseline.jsonl"
    assert reference_corpus.export_window(root, attack, attack=True) == 1
    assert reference_corpus.export_window(root, baseline, attack=False) == 1
    attack_row = json.loads(attack.read_text().splitlines()[0])
    baseline_row = json.loads(baseline.read_text().splitlines()[0])
    assert attack_row["ts"] == 120
    assert baseline_row["ts"] == 300


def test_rule_from_field_roundtrips():
    rule = reference_corpus.rule_from_field("sensor", "endpoint")
    conditions = defense_eval.parse_rule(rule)
    assert conditions[0].field == "sensor"
    assert conditions[0].value == "endpoint"


def test_evaluate_rule_against_exported_windows(tmp_path):
    root = _corpus(tmp_path)
    target = tmp_path / "attack.jsonl"
    control = tmp_path / "baseline.jsonl"
    reference_corpus.export_window(root, target, attack=True)
    reference_corpus.export_window(root, control, attack=False)
    rule = reference_corpus.rule_from_field("sensor", "endpoint")
    result = defense_eval.evaluate_rule(rule, target.read_text(), control.read_text())
    assert result.verdict in ("pass", "fail", "inconclusive")
    assert result.target.total == 1
    assert result.control.total == 1

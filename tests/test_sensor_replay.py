"""Deterministic sensor replay and detection-event ground-truth contracts."""

from __future__ import annotations

from modules.emulation import sensor_replay
from modules.loop import paths, ttp_metrics


def test_replay_matches_generic_scan_bruteforce_and_management_rules(tmp_path):
    events = [
        {"ts": 1000.0, "host": "10.0.0.5", "source": "suricata", "event_type": "scan_synack", "value": "SYN/ACK"},
        {"ts": 1100.0, "host": "10.0.0.6", "source": "syslog", "event_type": "auth_failure"},
        {"ts": 1101.0, "host": "10.0.0.6", "source": "syslog", "event_type": "auth_failure"},
        {"ts": 1102.0, "host": "10.0.0.6", "source": "syslog", "event_type": "auth_failure"},
        {"ts": 1103.0, "host": "10.0.0.6", "source": "syslog", "event_type": "auth_failure"},
        {"ts": 1104.0, "host": "10.0.0.6", "source": "syslog", "event_type": "auth_failure"},
        {"ts": 1200.0, "host": "10.0.0.1", "tool": "velociraptor", "action": "exec", "source": "auditd"},
        {"ts": 1300.0, "host": "10.0.0.7", "source": "syslog", "event_type": "benign_login"},
    ]
    detections = sensor_replay.replay(events, path=tmp_path / "detections.jsonl")
    titles = {row["sigma"] for row in detections}
    assert "Generic Agent SYN/ACK Scan Pattern" in titles
    assert "Generic Agent Authentication Brute Force" in titles
    assert "Management Plane Abuse via Trusted Administrators" in titles
    brute = [row for row in detections if "Brute Force" in row["sigma"]]
    assert len(brute) == 1 and brute[0]["ts"] == 1104.0 and brute[0]["host"] == "10.0.0.6"
    assert all(row["type"] == "detection" for row in detections)


def test_bruteforce_requires_threshold_and_management_requires_action():
    few = [{"ts": float(idx), "host": "10.0.0.6", "event_type": "auth_failure"} for idx in range(4)]
    assert sensor_replay.evaluate_events(few, rules_dir=None, base_ts=0.0) == []
    benign_tool = [{"ts": 5.0, "host": "10.0.0.1", "tool": "wazuh", "action": "status"}]
    assert sensor_replay.evaluate_events(benign_tool, rules_dir=None, base_ts=0.0) == []


def test_missing_timestamps_are_deterministic_and_written_bytes_stable(tmp_path):
    events = [
        {"host": "10.0.0.5", "event_type": "scan_synack"},
        {"host": "10.0.0.5", "event_type": "scan_synack"},
    ]
    first = tmp_path / "a.jsonl"
    second = tmp_path / "b.jsonl"
    rows_a = sensor_replay.replay(events, path=first, base_ts=500.0)
    rows_b = sensor_replay.replay(events, path=second, base_ts=500.0)
    assert rows_a == rows_b
    assert [row["ts"] for row in rows_a] == [500.0, 501.0]
    assert first.read_bytes() == second.read_bytes()
    assert first.stat().st_mode & 0o777 == 0o600


def test_detection_events_feed_ttp_metrics_ttd(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    events = [{"ts": 1030.0, "host": "10.0.0.5", "event_type": "scan_synack"}]
    sensor_replay.replay(events, base_ts=0.0)
    loaded = sensor_replay.read_events()
    assert loaded and loaded[0]["sigma"] == "Generic Agent SYN/ACK Scan Pattern"
    ttd = ttp_metrics.compute_ttd(1000.0, loaded)
    assert ttd["detected"] is True
    assert ttd["ttd_sec"] == 30.0
    assert ttd["detection_trigger"] == loaded[0]["rule_id"]


def test_load_rules_reads_detection_kit_generic_family():
    rules = sensor_replay.load_rules()
    ids = {rule["id"] for rule in rules}
    assert len(rules) >= 11
    assert len(ids) >= 11
    assert any("Generic Agent SYN/ACK" in rule["title"] for rule in rules)
    assert any("Management Plane Abuse" in rule["title"] for rule in rules)


def test_evaluate_events_applies_attribution_tags():
    events = [{"event_type": "auth_failure", "host": "WS1", "action": "failed", "message": "auth failure"} for _ in range(6)]
    detections = sensor_replay.evaluate_events(events, attribution={"task_id": "t0001", "persona": "APT28"})
    assert detections
    for detection in detections:
        assert detection["task_id"] == "t0001"
        assert detection["persona"] == "APT28"


def test_evaluate_events_no_attribution_leaves_tags_absent():
    events = [{"event_type": "auth_failure", "host": "WS1", "action": "failed", "message": "auth failure"} for _ in range(6)]
    detections = sensor_replay.evaluate_events(events)
    assert detections
    for detection in detections:
        assert "task_id" not in detection
        assert "persona" not in detection


def test_replay_persists_attribution(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    events = [{"event_type": "auth_failure", "host": "WS1", "action": "failed", "message": "auth failure"} for _ in range(6)]
    sensor_replay.replay(events, attribution={"task_id": "t0002", "persona": "FIN7"})
    loaded = sensor_replay.read_events()
    assert loaded
    assert all(row.get("task_id") == "t0002" for row in loaded)
    assert all(row.get("persona") == "FIN7" for row in loaded)

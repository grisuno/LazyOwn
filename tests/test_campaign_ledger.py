"""Unit tests for the campaign ledger reader and normalisers."""

from __future__ import annotations

import json

import pytest

from modules.campaign_ledger import CampaignLedger, source_for
from modules.campaign_store import CampaignStore


def _write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


@pytest.fixture
def tree(tmp_path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    _write(
        sessions / "outcomes.jsonl",
        [
            {
                "ts": 10.0,
                "event": {
                    "kind": "shell",
                    "host": "10.0.0.5",
                    "task_id": "t0001",
                    "title": "root shell",
                    "command": "sshpass -p hunter2 ssh root@10.0.0.5",
                    "output": "uid=0(root)",
                    "success": True,
                    "severity": "high",
                    "mitre_id": "T1078",
                },
                "sinks": {"world_model": True},
            }
        ],
    )
    _write(
        sessions / "events.jsonl",
        [
            {
                "id": "e1",
                "ts": 11.0,
                "category": "command",
                "event_type": "nmap",
                "source": "cli",
                "severity": "info",
                "payload": {"command": "nmap -sT 10.0.0.5", "exit_code": 0, "output_snippet": "22 open"},
                "target": "10.0.0.5",
            }
        ],
    )
    _write(
        sessions / "lazy_changes.jsonl",
        [
            {
                "kind": "port_opened",
                "ip": "10.0.0.5",
                "port": 22,
                "before": None,
                "after": {"service": "ssh"},
                "detected": 12.0,
            }
        ],
    )
    _write(
        sessions / "lazy" / "activity_t0001.jsonl",
        [{"ts": 13.0, "task": "t0001", "worker": "w1", "kind": "bash", "text": "running nmap", "intent_id": 3}],
    )
    _write(
        sessions / "lazy" / "traffic_t0001.jsonl",
        [
            {
                "ts": 14.0,
                "kind": "bash",
                "command": "id",
                "output": "uid=0(root)",
                "digest": "abc",
                "meta": {"intent": 3},
            }
        ],
    )
    _write(
        sessions / "lazy" / "guard_audit_t0001.jsonl",
        [
            {
                "ts": 15.0,
                "tool": "Bash",
                "action": "deny",
                "reason": "scope",
                "command": "rm -rf /",
                "intent_id": 4,
                "source": "worker",
            }
        ],
    )
    _write(
        sessions / "beacon_10_0_0_5_abc.records.jsonl",
        [
            {
                "client_id": "beacon_10_0_0_5_abc",
                "output": "ok",
                "hostname": "DC01",
                "ips": "10.0.0.5, 10.0.2.15",
                "user": "Administrator",
                "command": "whoami",
                "timestamp": "2026-12-07T02:36:01+00:00",
            }
        ],
    )
    _write(
        sessions / "metrics.jsonl",
        [
            {
                "ts": "2026-12-07T02:36:01+00:00",
                "command": "ls",
                "args": "sessions",
                "duration_ms": 6,
                "success": True,
                "exit_code": 0,
                "source": "cli",
            }
        ],
    )
    _write(
        sessions / "decisions.jsonl",
        [
            {
                "ts": 16.0,
                "run_id": "task:t0001",
                "chosen": "bloodhound 10.0.0.5",
                "reason": "ad",
                "source": "bloodhound",
                "candidates": [],
                "filtered": [],
            }
        ],
    )
    _write(
        sessions / "autonomous_events.jsonl",
        [
            {
                "id": "a1",
                "ts": 17.0,
                "type": "lazynmap.recon_plan",
                "severity": "info",
                "payload": {"target": "10.0.0.5", "phase": "enum", "item_count": 5},
            }
        ],
    )
    _write(
        sessions / "worker_traces.jsonl",
        [
            {
                "ts": 18.0,
                "task_id": "t0001",
                "worker": "worker-1",
                "intent_id": 7,
                "cmd": "bloodhound 10.0.0.5",
                "state": "done",
                "blocked": "",
            }
        ],
    )
    _write(
        sessions / "lazy" / "deviations.jsonl",
        [
            {
                "ts": 19.0,
                "scope": "loop:t0001",
                "planned": "nmap -sV",
                "actual": "nmap -sT",
                "reason": "stealth",
                "source": "sanitizer",
            }
        ],
    )
    return sessions


@pytest.fixture
def store(tmp_path):
    instance = CampaignStore(tmp_path / "campaign.db")
    instance.initialize()
    yield instance
    instance.close()


def _ledger(sessions, store, **kwargs):
    return CampaignLedger(sessions, store, **kwargs)


def test_source_for_classifies_families(tmp_path):
    assert source_for("lazy/activity_t0009.jsonl").family == "activity"
    assert source_for("lazy/activity_t0009.jsonl").task_id == "t0009"
    assert source_for("beacon_1_2_3_4_ab.records.jsonl").family == "beacon"
    assert source_for("outcomes.jsonl.encrypted").encrypted is True
    assert source_for("notes.txt") is None


def test_sync_normalizes_every_family(tree, store):
    result = _ledger(tree, store).sync()
    assert result.events_inserted == 12
    assert result.frames_inserted == 1
    assert result.sources_scanned == 12
    assert result.line_errors == 0

    rows = {row["kind"]: row for row in store.query(limit=100)}
    outcome = rows["shell"]
    assert outcome["host"] == "10.0.0.5"
    assert "hunter2" not in outcome["command"]
    assert "***" in outcome["command"]
    assert outcome["output_ref"].startswith("blob:")
    assert outcome["mitre_id"] == "T1078"
    assert outcome["metadata"]["sinks"] == '{"world_model": true}'
    traffic = store.query(filters={"source": "lazy/traffic_t0001.jsonl"})[0]
    assert traffic["output_ref"].startswith("blob:")
    assert traffic["metadata"]["digest"] == "abc"
    assert rows["guard"]["guard"] == "deny"
    assert rows["beacon"]["host"] == "10.0.0.5"
    assert rows["trace"]["success"] is True
    assert rows["decision"]["task_id"] == "t0001"
    assert rows["decision"]["metadata"]["chosen"] == "bloodhound 10.0.0.5"
    assert rows["decision"]["metadata"]["source"] == "bloodhound"
    assert rows["lazynmap.recon_plan"]["host"] == "10.0.0.5"
    assert rows["command"]["success"] is True

    frames = store.world_frames()
    assert frames[0]["ip"] == "10.0.0.5"
    assert frames[0]["port"] == 22


def test_sync_is_idempotent(tree, store):
    ledger = _ledger(tree, store)
    assert ledger.sync().events_inserted == 12
    second = ledger.sync()
    assert second.events_inserted == 0
    assert second.frames_inserted == 0
    assert second.offsets_advanced == second.sources_scanned


def test_append_reads_only_new_lines(tree, store):
    ledger = _ledger(tree, store)
    ledger.sync()
    with (tree / "events.jsonl").open("a", encoding="utf-8") as handle:
        handle.write('{"ts": 21.0, "event_type": "whoami", "source": "cli", "payload": {}}\n')
    result = ledger.sync()
    assert result.events_inserted == 1
    assert store.stats()["events"] == 13


def test_truncation_resets_offset_and_keeps_dedupe(tree, store):
    ledger = _ledger(tree, store)
    ledger.sync()
    before = store.stats()["events"]
    (tree / "events.jsonl").write_text('{"ts": 22.0, "event_type": "new", "source": "cli"}\n', encoding="utf-8")
    ledger.sync()
    assert store.stats()["events"] == before + 1
    ledger.sync()
    assert store.stats()["events"] == before + 1


def test_corrupt_line_counts_error(tree, store):
    with (tree / "events.jsonl").open("a", encoding="utf-8") as handle:
        handle.write("{not json\n")
    result = _ledger(tree, store).sync()
    assert result.line_errors == 1


def test_encrypted_file_is_skipped_without_decryptor(tmp_path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "outcomes.jsonl.encrypted").write_bytes(b"ciphertext")
    store = CampaignStore(tmp_path / "c.db")
    store.initialize()
    result = _ledger(sessions, store).sync()
    assert result.sources_skipped == 1
    assert result.events_inserted == 0
    store.close()


def test_encrypted_file_reads_with_injected_decryptor(tmp_path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "outcomes.jsonl.encrypted").write_bytes(b"ciphertext")
    row = {"ts": 1.0, "event": {"kind": "discovery", "host": "10.0.0.9", "title": "decrypted"}}
    payload = (json.dumps(row) + "\n").encode()
    store = CampaignStore(tmp_path / "c.db")
    store.initialize()
    result = _ledger(sessions, store, decryptor=lambda path: payload).sync()
    assert result.events_inserted == 1
    assert store.query()[0]["host"] == "10.0.0.9"
    store.close()


def test_max_events_stops_mid_file_and_resumes(tree, store):
    traffic = tree / "lazy" / "traffic_t0001.jsonl"
    _write(
        traffic,
        [
            {"ts": 30.0, "kind": "bash", "command": "one", "output": "a", "meta": {}},
            {"ts": 31.0, "kind": "bash", "command": "two", "output": "b", "meta": {}},
        ],
    )
    ledger = _ledger(tree, store, max_events=1)
    traffic_source = source_for("lazy/traffic_t0001.jsonl")
    assert traffic_source is not None
    first = ledger.sync(sources=[traffic_source])
    assert first.events_inserted == 1
    offset = store.get_offset("lazy/traffic_t0001.jsonl")
    assert offset.last_line == 1
    second = ledger.sync(sources=[traffic_source])
    assert second.events_inserted == 1
    assert store.get_offset("lazy/traffic_t0001.jsonl").last_line == 2
